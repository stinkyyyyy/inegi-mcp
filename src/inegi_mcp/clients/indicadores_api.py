"""Banco de Indicadores v2.0 client with statistical enrichment and zero-token fallback."""

from __future__ import annotations

import statistics
from typing import Any

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.catalogs.indicators_catalog import IndicatorsCatalog
from inegi_mcp.config import InegiConfig
from inegi_mcp.errors import InegiUpstreamError
from inegi_mcp.http_client import InegiHttpClient

INDICADORES_API_BASE = "https://www.inegi.org.mx/app/api/indicadores/desarrolladores/jsonxml/INDICATOR"


def _compute_stats(observations: list[dict[str, Any]]) -> dict[str, Any]:
    numeric: list[tuple[str, float]] = []
    for obs in observations:
        period = str(obs.get("TIME_PERIOD") or "").strip()
        raw_val = obs.get("OBS_VALUE")
        if raw_val in (None, "", "null"):
            continue
        try:
            numeric.append((period, float(raw_val)))
        except (TypeError, ValueError):
            continue

    numeric.sort(key=lambda item: item[0])
    if not numeric:
        return {"count": 0}

    values = [v for _, v in numeric]
    latest_period, latest_val = numeric[-1]
    stats: dict[str, Any] = {
        "count": len(numeric),
        "first_period": numeric[0][0],
        "first_value": numeric[0][1],
        "latest_period": latest_period,
        "latest_value": latest_val,
        "min": min(values),
        "max": max(values),
        "mean": round(statistics.mean(values), 4),
    }
    if len(numeric) >= 2:
        prev_period, prev_val = numeric[-2]
        stats["previous_period"] = prev_period
        stats["previous_value"] = prev_val
        stats["change_abs"] = round(latest_val - prev_val, 4)
        if prev_val != 0:
            stats["period_over_period_pct"] = round(((latest_val - prev_val) / abs(prev_val)) * 100.0, 3)

    # YoY match if period starts with YYYY
    if len(latest_period) >= 4 and latest_period[:4].isdigit():
        prev_year_period = f"{int(latest_period[:4]) - 1}{latest_period[4:]}"
        yoy_match = next((v for p, v in numeric if p == prev_year_period), None)
        if yoy_match is not None and yoy_match != 0:
            stats["yoy_period"] = prev_year_period
            stats["yoy_value"] = yoy_match
            stats["yoy_pct"] = round(((latest_val - yoy_match) / abs(yoy_match)) * 100.0, 3)

    return stats


class IndicadoresClient:
    """Queries INEGI Banco de Indicadores v2.0 with graceful zero-token local fallback."""

    def __init__(
        self,
        *,
        config: InegiConfig,
        http: InegiHttpClient,
        catalog: IndicatorsCatalog,
        geo: GeoCatalog,
    ) -> None:
        self.config = config
        self.http = http
        self.catalog = catalog
        self.geo = geo

    async def query(
        self,
        indicator: str,
        *,
        area: str = "00",
        recent_only: bool = False,
        source: str = "auto",
        lang: str = "es",
    ) -> dict[str, Any]:
        # 1. Resolve indicator ID & metadata
        ind_str = indicator.strip()
        meta: dict[str, Any] | None = None
        if ind_str.isdigit():
            meta = self.catalog.get_by_id(ind_str)
            indicator_id = ind_str
        else:
            hits = self.catalog.search(ind_str, limit=5)
            if not hits:
                return {
                    "ok": False,
                    "error": f"No matching indicator found in catalog for '{indicator}'.",
                    "hint": "Try `inegi_search_catalog` or pass a numeric INEGI indicator ID directly.",
                }
            meta = hits[0]
            indicator_id = str(meta["id"])

        # 2. Resolve geographic area code
        area_clean = area.strip() or "00"
        area_info: dict[str, Any] | None = None
        if area_clean != "00" and not area_clean.isdigit():
            geo_res = await self.geo.resolve(area_clean)
            if geo_res.get("matches"):
                top = geo_res["matches"][0]
                area_clean = str(top["cvegeo"])
                area_info = top

        token = self.config.effective_indicadores_token
        if not token:
            return await self._zero_token_fallback(
                indicator_id=indicator_id,
                meta=meta,
                area_code=area_clean,
                area_info=area_info,
            )

        # 3. Query live Banco de Indicadores v2.0 (auto-trying BISE <-> BIE if needed)
        sources_to_try = (
            [source.upper()]
            if source.lower() != "auto"
            else ([meta["source"], "BIE" if meta["source"] == "BISE" else "BISE"] if meta else ["BISE", "BIE"])
        )
        recent_str = "true" if recent_only else "false"
        last_err: Exception | None = None

        for src in sources_to_try:
            url = (
                f"{INDICADORES_API_BASE}/{indicator_id}/{lang}/{area_clean}/"
                f"{recent_str}/{src}/2.0/{token}?type=json"
            )
            try:
                payload = await self.http.get_json(url)
                series = payload.get("Series") or []
                if not series:
                    continue
                s0 = series[0]
                obs = s0.get("OBSERVATIONS") or []
                stats = _compute_stats(obs)
                return {
                    "mode": "live_api",
                    "indicator_id": indicator_id,
                    "name": meta["name"] if meta else s0.get("INDICADOR"),
                    "source_bank": src,
                    "area_code": area_clean,
                    "area_info": area_info,
                    "unit": meta.get("unit") if meta else s0.get("UNIT"),
                    "frequency": meta.get("frequency") if meta else s0.get("FREQ"),
                    "last_update": s0.get("LASTUPDATE"),
                    "summary": stats,
                    "observations": [
                        {
                            "period": o.get("TIME_PERIOD"),
                            "value": o.get("OBS_VALUE"),
                            "status": o.get("OBS_STATUS"),
                        }
                        for o in obs
                    ],
                }
            except InegiUpstreamError as exc:
                last_err = exc
                continue

        return {
            "ok": False,
            "indicator_id": indicator_id,
            "area_code": area_clean,
            "error": f"INEGI Indicadores API returned no series ({last_err or 'empty Series'}).",
            "catalog_match": meta,
        }

    async def _zero_token_fallback(
        self,
        *,
        indicator_id: str,
        meta: dict[str, Any] | None,
        area_code: str,
        area_info: dict[str, Any] | None,
    ) -> dict[str, Any]:
        # Population & housing indicators can be served directly via wscatgeo/v2!
        pop_ids = {"1002000001", "1002000002", "1002000003", "3108001001"}
        if indicator_id in pop_ids:
            if area_code == "00":
                states = await self.geo.ensure_states()
                val_map = {
                    "1002000001": sum(s.get("pob_total") or 0 for s in states),
                    "1002000002": sum(s.get("pob_masculina") or 0 for s in states),
                    "1002000003": sum(s.get("pob_femenina") or 0 for s in states),
                    "3108001001": sum(s.get("total_viviendas_habitadas") or 0 for s in states),
                }
                return {
                    "mode": "zero_token_wscatgeo_v2",
                    "indicator_id": indicator_id,
                    "name": meta["name"] if meta else indicator_id,
                    "area_code": "00",
                    "area_name": "México (Nacional)",
                    "source": "INEGI Marco Geoestadístico / Censo de Población y Vivienda 2020",
                    "summary": {"latest_period": "2020", "latest_value": val_map[indicator_id]},
                }
            if area_info is None:
                res = await self.geo.resolve(area_code)
                area_info = res["matches"][0] if res.get("matches") else None
            if area_info:
                field_map = {
                    "1002000001": "pob_total",
                    "1002000002": "pob_masculina",
                    "1002000003": "pob_femenina",
                    "3108001001": "total_viviendas_habitadas",
                }
                return {
                    "mode": "zero_token_wscatgeo_v2",
                    "indicator_id": indicator_id,
                    "name": meta["name"] if meta else indicator_id,
                    "area_code": area_code,
                    "area_name": area_info.get("nomgeo"),
                    "source": "INEGI Marco Geoestadístico / Censo de Población y Vivienda 2020",
                    "summary": {
                        "latest_period": "2020",
                        "latest_value": area_info.get(field_map[indicator_id]),
                    },
                }

        return {
            "mode": "token_required_for_live_bie_bise",
            "indicator_id": indicator_id,
            "catalog_match": meta,
            "area_code": area_code,
            "area_info": area_info,
            "message": (
                "INEGI_TOKEN / INEGI_INDICADORES_TOKEN is not configured. "
                "Get a free token in ~30 seconds at https://www.inegi.org.mx/servicios/api_indicadores.html "
                "or load bulk datasets via `inegi_load_survey` (`censo_2020`, `enoe`, `enigh`, `envipe`, `censos_economicos`) "
                "and query them directly with zero token via `inegi_sql_query`."
            ),
        }
