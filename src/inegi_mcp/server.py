"""FastMCP server exposing INEGI hybrid lakehouse, catalog resolution, crawler, and APIs."""

from __future__ import annotations

import argparse
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.catalogs.indicators_catalog import IndicatorsCatalog
from inegi_mcp.catalogs.scian import ScianCatalog
from inegi_mcp.clients.curated_datasets import SURVEY_GUIDANCE, CuratedDatasetLoader
from inegi_mcp.clients.denue_hybrid import DenueHybridClient
from inegi_mcp.clients.descarga_masiva import DescargaMasivaClient
from inegi_mcp.clients.indicadores_api import IndicadoresClient
from inegi_mcp.clients.sakbe_api import SakbeClient
from inegi_mcp.config import InegiConfig
from inegi_mcp.errors import InegiError
from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine
from inegi_mcp.storage.ingestor import ArchiveIngestor


@dataclass
class AppState:
    config: InegiConfig
    http: InegiHttpClient
    engine: DuckDBEngine
    ingestor: ArchiveIngestor
    geo_catalog: GeoCatalog
    scian_catalog: ScianCatalog
    indicators_catalog: IndicatorsCatalog
    descarga_client: DescargaMasivaClient
    curated_loader: CuratedDatasetLoader
    indicadores_client: IndicadoresClient
    denue_client: DenueHybridClient
    sakbe_client: SakbeClient


def build_app_state(config: InegiConfig | None = None) -> AppState:
    cfg = config or InegiConfig()
    cfg.ensure_dirs()
    http = InegiHttpClient()
    engine = DuckDBEngine(cfg.db_path)
    ingestor = ArchiveIngestor(
        engine=engine,
        http=http,
        downloads_dir=cfg.downloads_dir,
        staging_dir=cfg.staging_dir,
        max_download_mb=cfg.inegi_max_download_mb,
    )
    geo_catalog = GeoCatalog(engine=engine, http=http)
    scian_catalog = ScianCatalog(engine=engine)
    indicators_catalog = IndicatorsCatalog(engine=engine)
    descarga_client = DescargaMasivaClient(http=http)
    curated_loader = CuratedDatasetLoader(
        engine=engine,
        ingestor=ingestor,
        descarga=descarga_client,
        geo=geo_catalog,
    )
    indicadores_client = IndicadoresClient(
        config=cfg,
        http=http,
        catalog=indicators_catalog,
        geo=geo_catalog,
    )
    denue_client = DenueHybridClient(
        config=cfg,
        http=http,
        engine=engine,
        geo=geo_catalog,
        scian=scian_catalog,
        loader=curated_loader,
    )
    sakbe_client = SakbeClient(config=cfg, http=http, geo=geo_catalog)
    return AppState(
        config=cfg,
        http=http,
        engine=engine,
        ingestor=ingestor,
        geo_catalog=geo_catalog,
        scian_catalog=scian_catalog,
        indicators_catalog=indicators_catalog,
        descarga_client=descarga_client,
        curated_loader=curated_loader,
        indicadores_client=indicadores_client,
        denue_client=denue_client,
        sakbe_client=sakbe_client,
    )


def _dir_size_mb(path: Any) -> float:
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 2)


def create_server(config: InegiConfig | None = None) -> FastMCP:
    """Create and configure the FastMCP server instance."""
    cfg = config or InegiConfig()

    @asynccontextmanager
    async def app_lifespan(server: FastMCP) -> AsyncIterator[AppState]:
        state = build_app_state(cfg)
        try:
            yield state
        finally:
            await state.http.aclose()
            state.engine.close()

    mcp = FastMCP(
        name="inegi-mcp",
        instructions=(
            "Hybrid INEGI Mexico data server: zero-token geographic resolution (wscatgeo/v2), "
            "SCIAN & Indicator semantic catalogs, Descarga Masiva portal crawler, local DuckDB "
            "analytical lakehouse (Censo 2020, DENUE, ENIGH, ENOE, ENVIPE, Censos Económicos), "
            "and optional live Banco de Indicadores / DENUE / SAKBÉ API fusion."
        ),
        lifespan=app_lifespan,
    )

    def _state(ctx: Context[Any, AppState, Any]) -> AppState:
        return ctx.request_context.lifespan_context

    def _status_payload(state: AppState) -> dict[str, Any]:
        return {
            "server": "inegi-mcp",
            "version": "0.1.0",
            "mode": "zero-token-first hybrid",
            "tokens_configured": {
                "indicadores_v2": bool(state.config.effective_indicadores_token),
                "denue_rest_v1": bool(state.config.effective_denue_token),
                "sakbe_v3_1": bool(state.config.effective_sakbe_token),
            },
            "storage": {
                "data_dir": str(state.config.inegi_data_dir),
                "db_path": str(state.config.db_path),
                "cache_size_mb": _dir_size_mb(state.config.inegi_data_dir),
                "max_download_mb": state.config.inegi_max_download_mb,
            },
            "duckdb_tables": state.engine.list_tables(),
            "ingested_datasets": state.engine.list_ingested_datasets(),
        }

    @mcp.tool()
    async def inegi_status(ctx: Context[Any, AppState, Any]) -> dict[str, Any]:
        """Show active INEGI capabilities, configured optional tokens, DuckDB tables, and cache size."""
        return _status_payload(_state(ctx))

    @mcp.tool()
    async def inegi_resolve_geography(
        ctx: Context[Any, AppState, Any],
        query: str,
        level: Literal["auto", "state", "municipality", "locality"] = "auto",
        state_hint: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Resolve Mexican states, municipalities, or localities into official INEGI cvegeo codes, coordinates, and census totals (zero token)."""
        try:
            return await _state(ctx).geo_catalog.resolve(
                query, level=level, state_hint=state_hint, limit=limit
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_search_catalog(
        ctx: Context[Any, AppState, Any],
        query: str,
        catalog: Literal["all", "scian", "indicadores"] = "all",
        limit: int = 15,
    ) -> dict[str, Any]:
        """Semantic search over SCIAN business activity codes and Banco de Indicadores metrics (zero token)."""
        state = _state(ctx)
        result: dict[str, Any] = {"query": query, "catalog": catalog}
        if catalog in ("all", "scian"):
            result["scian"] = state.scian_catalog.search(query, limit=limit)
        if catalog in ("all", "indicadores"):
            result["indicadores"] = state.indicators_catalog.search(query, limit=limit)
        return result

    @mcp.tool()
    async def inegi_query_indicator(
        ctx: Context[Any, AppState, Any],
        indicator: str,
        area: str = "00",
        recent_only: bool = False,
        source: Literal["auto", "BISE", "BIE"] = "auto",
    ) -> dict[str, Any]:
        """Query an INEGI Banco de Indicadores metric by numeric ID or natural language with YoY/PoP stats and zero-token Census/geo fallback."""
        try:
            return await _state(ctx).indicadores_client.query(
                indicator, area=area, recent_only=recent_only, source=source
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_denue_search(
        ctx: Context[Any, AppState, Any],
        activity: str | None = None,
        scian_code: str | None = None,
        location: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        radius_m: int = 2000,
        mode: Literal["auto", "bulk", "live"] = "auto",
        limit: int = 25,
    ) -> dict[str, Any]:
        """Search and aggregate Mexico's ~5.5M DENUE businesses by keyword, SCIAN code, location, or lat/lon + any radius."""
        try:
            return await _state(ctx).denue_client.search(
                activity=activity,
                scian_code=scian_code,
                location=location,
                lat=lat,
                lon=lon,
                radius_m=radius_m,
                mode=mode,
                limit=limit,
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_area_profile(
        ctx: Context[Any, AppState, Any],
        location: str,
        include_denue_summary: bool = True,
    ) -> dict[str, Any]:
        """Build a composite socioeconomic, schooling/connectivity, and business-density profile for a Mexican state, municipality, or locality."""
        state = _state(ctx)
        try:
            geo_res = await state.geo_catalog.resolve(location)
            matches = geo_res.get("matches") or []
            if not matches:
                return {"ok": False, "error": f"Could not resolve geography for '{location}'."}

            target = matches[0]
            cve_ent = str(target.get("cve_ent", "")).zfill(2)
            cve_mun = str(target.get("cve_mun", "")).zfill(3) if target.get("cve_mun") else None

            profile: dict[str, Any] = {
                "location": location,
                "resolved": target,
            }

            # Load state Censo 2020 ITER into DuckDB and extract socioeconomic metrics
            try:
                censo_load = await state.curated_loader.load("censo_2020", state=cve_ent)
                censo_tables = [t["table_name"] for t in censo_load.get("tables", [])]
                if censo_tables:
                    ctbl = censo_tables[0]
                    cols = {
                        c["column_name"].lower(): c["column_name"]
                        for c in state.engine.query_internal(f'DESCRIBE "{ctbl}"')
                    }
                    loc_filter = "lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'"
                    if cve_mun:
                        mun_filter = f"lpad(CAST(MUN AS VARCHAR), 3, '0') = '{cve_mun}' AND {loc_filter}"
                    else:
                        mun_filter = "lpad(CAST(MUN AS VARCHAR), 3, '0') = '000' AND lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'"

                    wanted_cols = [
                        "POBTOT", "POBFEM", "POBMAS", "P_15YMAS", "GRAPROES", "PEA",
                        "PE_INAC", "POCUPADA", "PDESOCUP", "PDER_SS", "PSINDER",
                        "VIVTOT", "TVIVHAB", "VPH_INTER", "VPH_CEL", "VPH_PC", "VPH_AUTOM",
                    ]
                    sel_exprs = [
                        f'TRY_CAST("{cols[w.lower()]}" AS DOUBLE) AS "{w}"'
                        for w in wanted_cols
                        if w.lower() in cols
                    ]
                    if sel_exprs:
                        rows = state.engine.query_internal(
                            f'SELECT {", ".join(sel_exprs)} FROM "{ctbl}" WHERE {mun_filter} LIMIT 1'
                        )
                        if rows:
                            r = rows[0]
                            pob = r.get("POBTOT") or 0
                            viv = r.get("TVIVHAB") or 0
                            pea = r.get("PEA") or 0
                            profile["censo_2020_iter"] = {
                                **r,
                                "derived_rates": {
                                    "internet_pct_dwellings": round((r["VPH_INTER"] / viv) * 100, 1)
                                    if viv and r.get("VPH_INTER") is not None
                                    else None,
                                    "social_security_pct_pop": round((r["PDER_SS"] / pob) * 100, 1)
                                    if pob and r.get("PDER_SS") is not None
                                    else None,
                                    "unemployment_pct_pea": round((r["PDESOCUP"] / pea) * 100, 2)
                                    if pea and r.get("PDESOCUP") is not None
                                    else None,
                                },
                            }
            except InegiError as exc:
                profile["censo_2020_iter_warning"] = str(exc)

            # Summarize DENUE if already loaded or requested
            if include_denue_summary:
                try:
                    denue_res = await state.denue_client.search(
                        location=target.get("cvegeo") or location,
                        mode="bulk",
                        limit=5,
                    )
                    profile["denue_summary"] = {
                        "total_establishments": denue_res.get("total_matches"),
                        "size_breakdown": denue_res.get("size_breakdown"),
                        "top_activities": denue_res.get("top_activities"),
                    }
                except InegiError as exc:
                    profile["denue_summary_warning"] = str(exc)

            return profile
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_route_sakbe(
        ctx: Context[Any, AppState, Any],
        origin: str,
        destination: str,
        route_preference: Literal["optima", "cuota", "libre", "compare"] = "compare",
        vehicle_type: int = 2,
    ) -> dict[str, Any]:
        """Compute road distance, travel time, and toll booth costs in Mexico via SAKBÉ v3.1 (or Haversine estimate without token)."""
        try:
            return await _state(ctx).sakbe_client.route(
                origin,
                destination,
                route_preference=route_preference,
                vehicle_type=vehicle_type,
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_load_survey(
        ctx: Context[Any, AppState, Any],
        dataset: Literal[
            "censo_2020", "denue", "enigh", "enoe", "envipe", "censos_economicos"
        ],
        state: str | None = None,
        scian_sector: str | None = None,
        year: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Auto-download and load a flagship INEGI survey/directory into local DuckDB (zero token)."""
        try:
            return await _state(ctx).curated_loader.load(
                dataset,
                state=state,
                scian_sector=scian_sector,
                year=year,
                force_refresh=force_refresh,
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_discover_datasets(
        ctx: Context[Any, AppState, Any],
        query: str = "",
        category: Literal[
            "all", "microdatos", "tabulados", "denue", "indicadores", "inv"
        ] = "all",
        format_filter: str | None = None,
        year: str | None = None,
        open_data_only: bool = False,
        max_results: int = 25,
    ) -> dict[str, Any]:
        """Crawl INEGI's Descarga Masiva & Microdatos catalog to discover downloadable ZIP archives (zero token)."""
        try:
            items = await _state(ctx).descarga_client.discover(
                query,
                category=category,
                format_filter=format_filter,
                year=year,
                open_data_only=open_data_only,
                max_results=max_results,
            )
            return {
                "query": query,
                "category": category,
                "count": len(items),
                "datasets": items,
            }
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_ingest_dataset(
        ctx: Context[Any, AppState, Any],
        download_url: str,
        dataset_id: str,
        program: str = "custom",
        period: str = "",
        table_prefix: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Download any discovered INEGI ZIP archive (.csv or .dbf) and load its tables + diccionario_de_datos into DuckDB."""
        try:
            return await _state(ctx).ingestor.ingest_zip_url(
                download_url,
                dataset_id=dataset_id,
                program=program,
                period=period,
                table_prefix=table_prefix,
                force=force,
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_describe_table(
        ctx: Context[Any, AppState, Any],
        table_name: str | None = None,
        column_search: str | None = None,
        sample_rows: int = 5,
    ) -> dict[str, Any]:
        """List loaded DuckDB tables or inspect a table's schema, sample rows, and official INEGI variable definitions."""
        state = _state(ctx)
        if not table_name:
            return {
                "tables": state.engine.list_tables(),
                "ingested_datasets": state.engine.list_ingested_datasets(),
            }
        try:
            return state.engine.describe_table(
                table_name, column_search=column_search, sample_rows=sample_rows
            )
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.tool()
    async def inegi_sql_query(
        ctx: Context[Any, AppState, Any],
        sql: str,
        max_rows: int = 100,
    ) -> dict[str, Any]:
        """Execute safe, read-only DuckDB SQL (SELECT/WITH) across loaded Censo, DENUE, and Survey tables. Macros: norm_txt(s), haversine_m(lat1, lon1, lat2, lon2)."""
        try:
            state = _state(ctx)
            cap = min(max_rows, state.config.inegi_sql_max_rows)
            return await state.engine.execute_readonly_sql(sql, max_rows=cap)
        except InegiError as exc:
            return {"ok": False, "error": str(exc)}

    @mcp.resource("inegi://status")
    async def status_resource(ctx: Context[Any, AppState, Any]) -> str:
        """Live JSON snapshot of configured tokens, loaded DuckDB tables, and disk cache usage."""
        return json.dumps(_status_payload(_state(ctx)), ensure_ascii=False, indent=2)

    @mcp.resource("inegi://catalogs/states")
    async def states_resource(ctx: Context[Any, AppState, Any]) -> str:
        """All 32 Mexican federal entities with official INEGI cve_ent codes and Census 2020 totals."""
        states = await _state(ctx).geo_catalog.ensure_states()
        return json.dumps(states, ensure_ascii=False, indent=2)

    @mcp.resource("inegi://catalogs/surveys-guide")
    async def surveys_guide_resource() -> str:
        """Methodology guide for querying INEGI microdata and open-data tables in DuckDB."""
        return json.dumps(
            {
                "sql_macros": {
                    "norm_txt(s)": "Lowercases and strips Spanish accents for accent-insensitive filtering.",
                    "haversine_m(lat1, lon1, lat2, lon2)": "Exact distance in meters between coordinates.",
                },
                "surveys": SURVEY_GUIDANCE,
            },
            ensure_ascii=False,
            indent=2,
        )

    @mcp.prompt()
    def site_selection_analysis(business_type: str, location: str) -> str:
        """Market-entry & competitor saturation workflow combining geography, census, and DENUE."""
        return (
            f"Run a data-backed site selection analysis for opening a '{business_type}' in '{location}':\n"
            "1. Call `inegi_resolve_geography` to obtain exact `cvegeo` and coordinates.\n"
            "2. Call `inegi_search_catalog` (catalog='scian') to identify exact SCIAN codes.\n"
            "3. Call `inegi_area_profile` for demographics, schooling, internet penetration, and business mix.\n"
            "4. Call `inegi_denue_search` with the target location/coordinates to map competitors by distance and size stratum.\n"
            "5. Use `inegi_sql_query` on `denue_bulk` and `censo_iter_*` to compute businesses per 10,000 inhabitants and summarize opportunities."
        )

    @mcp.prompt()
    def regional_socioeconomic_brief(location: str) -> str:
        """Deep socioeconomic, labor, income, and security briefing workflow."""
        return (
            f"Produce a concise, source-cited socioeconomic brief for '{location}':\n"
            "1. Resolve the region via `inegi_resolve_geography`.\n"
            "2. Run `inegi_area_profile` for Censo 2020 demographics, connectivity, and DENUE structure.\n"
            "3. Load `enoe`, `enigh`, or `envipe` via `inegi_load_survey` if labor, income, or security depth is needed, "
            "remembering to apply expansion weights (`fac_tri`, `factor`, `fac_hog`) in `inegi_sql_query`."
        )

    @mcp.prompt()
    def microdata_research(question: str, survey: str = "enigh") -> str:
        """Rigorous weighted statistical analysis workflow over INEGI survey microdata."""
        return (
            f"Answer '{question}' using INEGI survey '{survey}':\n"
            "1. Read `inegi://catalogs/surveys-guide` for required expansion weights.\n"
            f"2. Load `{survey}` via `inegi_load_survey` (or discover via `inegi_discover_datasets`).\n"
            "3. Inspect table columns and variable meanings via `inegi_describe_table`.\n"
            "4. Run weighted SQL aggregations via `inegi_sql_query` and report sample vs expanded population totals."
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="INEGI Hybrid MCP Server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default="stdio",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    server = create_server()
    server.settings.host = args.host
    server.settings.port = args.port
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
