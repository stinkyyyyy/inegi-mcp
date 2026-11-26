"""Hybrid DENUE engine combining zero-token DuckDB bulk analytics with live DENUE REST v1."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import quote

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.catalogs.scian import ScianCatalog
from inegi_mcp.clients.curated_datasets import CuratedDatasetLoader
from inegi_mcp.config import InegiConfig
from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine

DENUE_API_BASE = "https://www.inegi.org.mx/app/api/denue/v1/consulta"


class DenueHybridClient:
    """Searches and aggregates Mexico's ~5.5M DENUE establishments."""

    def __init__(
        self,
        *,
        config: InegiConfig,
        http: InegiHttpClient,
        engine: DuckDBEngine,
        geo: GeoCatalog,
        scian: ScianCatalog,
        loader: CuratedDatasetLoader,
    ) -> None:
        self.config = config
        self.http = http
        self.engine = engine
        self.geo = geo
        self.scian = scian
        self.loader = loader

    async def search(
        self,
        *,
        activity: str | None = None,
        scian_code: str | None = None,
        location: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        radius_m: int = 2000,
        mode: Literal["auto", "bulk", "live"] = "auto",
        limit: int = 25,
    ) -> dict[str, Any]:
        resolved_geo: dict[str, Any] | None = None
        cve_ent: str | None = None
        cve_mun: str | None = None

        if location:
            geo_res = await self.geo.resolve(location)
            if geo_res.get("matches"):
                resolved_geo = geo_res["matches"][0]
                cve_ent = resolved_geo.get("cve_ent")
                cve_mun = resolved_geo.get("cve_mun")
                if lat is None and lon is None and resolved_geo.get("latitud") is not None:
                    lat = float(resolved_geo["latitud"])
                    lon = float(resolved_geo["longitud"])

        resolved_scian: dict[str, Any] | None = None
        sector_denue: str | None = None
        scian_prefix: str | None = scian_code.strip() if scian_code else None
        if not scian_prefix and activity:
            scian_hits = self.scian.search(activity, limit=3)
            if scian_hits:
                resolved_scian = scian_hits[0]
                sector_denue = resolved_scian.get("sector_denue_code")
                if resolved_scian["level"] in ("clase", "subsector"):
                    scian_prefix = resolved_scian["code"]
        elif scian_prefix:
            scian_hits = self.scian.search(scian_prefix, limit=1)
            if scian_hits:
                resolved_scian = scian_hits[0]
                sector_denue = resolved_scian.get("sector_denue_code")
            elif len(scian_prefix) >= 2:
                sector_denue = scian_prefix[:2]

        token = self.config.effective_denue_token
        can_use_live = bool(token and lat is not None and lon is not None and radius_m <= 5000)
        if mode == "live" and not token:
            return {
                "ok": False,
                "error": "mode='live' requested but INEGI_DENUE_TOKEN / INEGI_TOKEN is unset.",
                "hint": "Use mode='auto' or mode='bulk' for zero-token DuckDB DENUE search.",
            }

        if mode == "live" or (mode == "auto" and can_use_live and not self.engine.table_exists("denue_bulk")):
            return await self._search_live(
                activity=activity or (resolved_scian["title_es"] if resolved_scian else "todos"),
                lat=lat,
                lon=lon,
                radius_m=min(radius_m, 5000),
                cve_ent=cve_ent,
                limit=limit,
                token=token or "",
                resolved_geo=resolved_geo,
                resolved_scian=resolved_scian,
            )

        # Bulk DuckDB mode (zero-token, unlimited radius, full SQL aggregations)
        return await self._search_bulk(
            activity=activity,
            scian_prefix=scian_prefix,
            sector_denue=sector_denue,
            cve_ent=cve_ent,
            cve_mun=cve_mun,
            lat=lat,
            lon=lon,
            radius_m=radius_m,
            limit=limit,
            resolved_geo=resolved_geo,
            resolved_scian=resolved_scian,
        )

    async def _search_live(
        self,
        *,
        activity: str,
        lat: float | None,
        lon: float | None,
        radius_m: int,
        cve_ent: str | None,
        limit: int,
        token: str,
        resolved_geo: dict[str, Any] | None,
        resolved_scian: dict[str, Any] | None,
    ) -> dict[str, Any]:
        term = quote(activity.strip() or "todos")
        if lat is not None and lon is not None:
            url = f"{DENUE_API_BASE}/Buscar/{term}/{lat},{lon}/{radius_m}/{token}"
        elif cve_ent:
            url = f"{DENUE_API_BASE}/BuscarEntidad/{term}/{cve_ent}/1/{max(1, limit)}/{token}"
        else:
            url = f"{DENUE_API_BASE}/BuscarEntidad/{term}/00/1/{max(1, limit)}/{token}"

        data = await self.http.get_json(url)
        rows = data if isinstance(data, list) else []
        return {
            "mode": "live_api",
            "count_returned": len(rows[:limit]),
            "resolved_geography": resolved_geo,
            "resolved_scian": resolved_scian,
            "establishments": rows[:limit],
        }

    async def _search_bulk(
        self,
        *,
        activity: str | None,
        scian_prefix: str | None,
        sector_denue: str | None,
        cve_ent: str | None,
        cve_mun: str | None,
        lat: float | None,
        lon: float | None,
        radius_m: int,
        limit: int,
        resolved_geo: dict[str, Any] | None,
        resolved_scian: dict[str, Any] | None,
    ) -> dict[str, Any]:
        # Pick smallest sufficient DENUE slice to ingest lazily
        if cve_ent:
            load_res = await self.loader.load("denue", state=cve_ent)
        elif sector_denue:
            load_res = await self.loader.load("denue", scian_sector=sector_denue)
        else:
            return {
                "ok": False,
                "error": "Provide a `location` (state/municipality) or `activity`/`scian_code` for bulk DENUE.",
            }

        # Inspect column names (DENUE CSVs use lowercase or uppercase depending on edition)
        cols_info = self.engine.query_internal('DESCRIBE "denue_bulk"')
        col_map = {c["column_name"].lower(): c["column_name"] for c in cols_info}

        c_name = col_map.get("nom_estab", "nom_estab")
        c_raz = col_map.get("raz_social", "raz_social")
        c_cod = col_map.get("codigo_act", "codigo_act")
        c_act = col_map.get("nombre_act", "nombre_act")
        c_ocu = col_map.get("per_ocu", "per_ocu")
        c_ent = col_map.get("cve_ent", "cve_ent")
        c_mun = col_map.get("cve_mun", "cve_mun")
        c_loc = col_map.get("municipio", "municipio")
        c_col = col_map.get("nomb_asent", "nomb_asent")
        c_lat = col_map.get("latitud", "latitud")
        c_lon = col_map.get("longitud", "longitud")

        where_parts: list[str] = ["1=1"]
        params: list[Any] = []

        if cve_ent and c_ent in col_map.values():
            where_parts.append(f'lpad(CAST("{c_ent}" AS VARCHAR), 2, \'0\') = ?')
            params.append(cve_ent.zfill(2))
        if cve_mun and c_mun in col_map.values():
            where_parts.append(f'lpad(CAST("{c_mun}" AS VARCHAR), 3, \'0\') = ?')
            params.append(cve_mun.zfill(3))

        if scian_prefix:
            where_parts.append(f'CAST("{c_cod}" AS VARCHAR) LIKE ?')
            params.append(f"{scian_prefix}%")
        elif activity:
            where_parts.append(
                f'(norm_txt("{c_name}") LIKE ? OR norm_txt("{c_act}") LIKE ? OR norm_txt("{c_raz}") LIKE ?)'
            )
            pat = f"%{activity.strip().lower()}%"
            params.extend([pat, pat, pat])

        dist_expr = "NULL::DOUBLE"
        order_expr = f'"{c_name}" ASC'
        if lat is not None and lon is not None:
            dist_expr = (
                f'round(haversine_m(TRY_CAST("{c_lat}" AS DOUBLE), '
                f'TRY_CAST("{c_lon}" AS DOUBLE), ?, ?), 1)'
            )
            where_parts.append(
                f'TRY_CAST("{c_lat}" AS DOUBLE) IS NOT NULL '
                f'AND TRY_CAST("{c_lon}" AS DOUBLE) IS NOT NULL '
                f'AND haversine_m(TRY_CAST("{c_lat}" AS DOUBLE), TRY_CAST("{c_lon}" AS DOUBLE), ?, ?) <= ?'
            )
            order_expr = "distance_m ASC"

        where_sql = " AND ".join(where_parts)
        select_params = ([lat, lon] if lat is not None and lon is not None else []) + params + (
            [lat, lon, float(radius_m)] if lat is not None and lon is not None else []
        )

        items = self.engine.query_internal(
            f"""
            SELECT "{c_name}" AS nom_estab,
                   "{c_raz}" AS raz_social,
                   "{c_cod}" AS codigo_act,
                   "{c_act}" AS nombre_act,
                   "{c_ocu}" AS per_ocu,
                   "{c_loc}" AS municipio,
                   "{c_col}" AS colonia,
                   TRY_CAST("{c_lat}" AS DOUBLE) AS latitud,
                   TRY_CAST("{c_lon}" AS DOUBLE) AS longitud,
                   {dist_expr} AS distance_m
            FROM denue_bulk
            WHERE {where_sql}
            ORDER BY {order_expr}
            LIMIT ?
            """,
            [*select_params, limit],
        )

        # Compute summary counts across the matched subset (without limit)
        count_params = params + ([lat, lon, float(radius_m)] if lat is not None and lon is not None else [])
        summary = self.engine.query_internal(
            f'SELECT count(*) AS total_matches FROM denue_bulk WHERE {where_sql}',
            count_params,
        )
        size_breakdown = self.engine.query_internal(
            f"""
            SELECT "{c_ocu}" AS size_stratum, count(*) AS count
            FROM denue_bulk
            WHERE {where_sql}
            GROUP BY 1
            ORDER BY count DESC
            LIMIT 10
            """,
            count_params,
        )
        top_classes = self.engine.query_internal(
            f"""
            SELECT "{c_cod}" AS codigo_act, "{c_act}" AS nombre_act, count(*) AS count
            FROM denue_bulk
            WHERE {where_sql}
            GROUP BY 1, 2
            ORDER BY count DESC
            LIMIT 10
            """,
            count_params,
        )

        return {
            "mode": "bulk_duckdb",
            "dataset_loaded": load_res.get("dataset_id"),
            "total_matches": summary[0]["total_matches"] if summary else 0,
            "count_returned": len(items),
            "resolved_geography": resolved_geo,
            "resolved_scian": resolved_scian,
            "size_breakdown": size_breakdown,
            "top_activities": top_classes,
            "establishments": items,
        }
