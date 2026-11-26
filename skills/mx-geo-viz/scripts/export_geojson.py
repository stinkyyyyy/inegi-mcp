#!/usr/bin/env python3
"""Export read-only DuckDB SQL query results into GeoJSON and interactive MapLibre HTML."""

from __future__ import annotations

import argparse
import asyncio
import html
import json
from pathlib import Path
from typing import Any

from inegi_mcp.config import InegiConfig
from inegi_mcp.storage.duckdb_engine import DuckDBEngine

MX_LAT_MIN, MX_LAT_MAX = 14.4, 32.8
MX_LON_MIN, MX_LON_MAX = -118.5, -86.5
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "resources" / "maplibre-explorer-template.html"


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def export_query(
    *,
    db_path: Path,
    sql: str,
    lat_col: str = "latitud",
    lon_col: str = "longitud",
    max_rows: int = 5000,
    check_mexico_bbox: bool = True,
    out_geojson: Path | None = None,
    out_html: Path | None = None,
    title: str = "INEGI Geospatial Explorer",
) -> dict[str, Any]:
    """Run a validated read-only SQL query and export GeoJSON / MapLibre HTML."""
    engine = DuckDBEngine(db_path)
    try:
        # validate_readonly_sql runs inside execute_readonly_sql; allow up to 1000 per call or chunked
        res = asyncio.run(engine.execute_readonly_sql(sql, max_rows=min(max_rows, 1000)))
    finally:
        engine.close()

    features: list[dict[str, Any]] = []
    skipped = 0
    for row in res["rows"]:
        lat = _to_float(row.get(lat_col))
        lon = _to_float(row.get(lon_col))
        if lat is None or lon is None:
            skipped += 1
            continue
        if check_mexico_bbox and not (
            MX_LAT_MIN <= lat <= MX_LAT_MAX and MX_LON_MIN <= lon <= MX_LON_MAX
        ):
            skipped += 1
            continue

        props = {k: v for k, v in row.items() if k not in (lat_col, lon_col)}
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": props,
            }
        )

    fc = {"type": "FeatureCollection", "features": features}

    if out_geojson:
        out_geojson.parent.mkdir(parents=True, exist_ok=True)
        out_geojson.write_text(json.dumps(fc, ensure_ascii=False, indent=2), encoding="utf-8")

    if out_html:
        out_html.parent.mkdir(parents=True, exist_ok=True)
        tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
        safe_json = json.dumps(fc, ensure_ascii=False).replace("</", "<\\/")
        rendered = tpl.replace("__MAP_TITLE__", html.escape(title)).replace(
            "__GEOJSON_PAYLOAD__", safe_json
        )
        out_html.write_text(rendered, encoding="utf-8")

    return {
        "features_exported": len(features),
        "skipped_invalid_or_oob": skipped,
        "out_geojson": str(out_geojson) if out_geojson else None,
        "out_html": str(out_html) if out_html else None,
    }


def main() -> None:
    cfg = InegiConfig()
    parser = argparse.ArgumentParser(description="Export INEGI DuckDB query to GeoJSON & MapLibre HTML.")
    parser.add_argument("--db", type=Path, default=cfg.db_path, help="Path to inegi.duckdb")
    parser.add_argument("--sql", required=True, help="Read-only SELECT/WITH SQL returning lat/lon columns")
    parser.add_argument("--lat-col", default="latitud", help="Latitude column name")
    parser.add_argument("--lon-col", default="longitud", help="Longitude column name")
    parser.add_argument("--max-rows", type=int, default=1000, help="Row cap (<= 1000)")
    parser.add_argument("--no-bbox-check", action="store_true", help="Disable Mexico bounding-box filter")
    parser.add_argument("--out-geojson", type=Path, help="Output GeoJSON file path")
    parser.add_argument("--out-html", type=Path, help="Output standalone MapLibre HTML path")
    parser.add_argument("--title", default="INEGI Geospatial Explorer", help="Map title")
    args = parser.parse_args()

    summary = export_query(
        db_path=args.db,
        sql=args.sql,
        lat_col=args.lat_col,
        lon_col=args.lon_col,
        max_rows=args.max_rows,
        check_mexico_bbox=not args.no_bbox_check,
        out_geojson=args.out_geojson,
        out_html=args.out_html,
        title=args.title,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
