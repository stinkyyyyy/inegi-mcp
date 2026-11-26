---
name: mx-geo-viz
description: >-
  Export INEGI DuckDB geospatial queries (DENUE businesses, Censo localities,
  industrial clusters) into RFC 7946 GeoJSON and standalone zero-key interactive
  MapLibre GL JS dark-mode HTML maps. Activate when a user asks to map,
  visualize, plot, or export GeoJSON/HTML maps of Mexican INEGI data.
license: MIT
---

# Mexico Geospatial Visualizer (`mx-geo-viz`)

Turn `inegi-mcp` DuckDB SQL outputs directly into valid GeoJSON and self-contained interactive dark-mode MapLibre maps with zero external API keys.

## When to Activate

- User asks to "map", "plot", "visualize on a map", or "export GeoJSON" for DENUE establishments, Censo localities, or site-selection candidates.
- User wants an interactive browser explorer showing competitor clusters, heatmaps, or corporate branches across Mexico.

## Workflow

1. **Ensure Target Data Is Loaded in DuckDB**
   - Load state/sector data with `inegi_load_survey` or `inegi_denue_search` so `~/.local/share/inegi-mcp/inegi.duckdb` holds the rows to plot.
2. **Design & Validate the Read-Only SQL Query**
   - Verify column names first via `inegi_describe_table` or `inegi_sql_query`.
   - Always project clean coordinates (`TRY_CAST(latitud AS DOUBLE) AS latitud`, `TRY_CAST(longitud AS DOUBLE) AS longitud`) plus useful tooltip/coloring columns (`nom_estab`, `nombre_act`, `per_ocu`, `municipio`).
   - Always validate Mexico bounding-box coordinates (`latitud BETWEEN 14.5 AND 32.8 AND longitud BETWEEN -118.5 AND -86.5`).
3. **Export GeoJSON + Interactive MapLibre HTML Explorer**
   - Run [the GeoJSON/HTML exporter script](./scripts/export_geojson.py) using the `inegi-mcp` virtualenv Python:
     ```bash
     /home/stinkyyy/dev/inegi-mcp/.venv/bin/python \
       /home/stinkyyy/dev/inegi-mcp/skills/mx-geo-viz/scripts/export_geojson.py \
       --sql "SELECT nom_estab, nombre_act, per_ocu, municipio, TRY_CAST(latitud AS DOUBLE) AS latitud, TRY_CAST(longitud AS DOUBLE) AS longitud FROM denue_bulk WHERE CAST(codigo_act AS VARCHAR) LIKE '722515%' AND cve_ent = '19' LIMIT 2500" \
       --title "Cafeterías en Nuevo León (DENUE)" \
       --out-geojson ./cafes_nl.geojson \
       --out-html ./cafes_nl_map.html
     ```
   - The HTML output embeds the GeoJSON directly inside [the MapLibre explorer template](./resources/maplibre-explorer-template.html) with CARTO Dark Matter vector tiles — openable directly in any browser without running a backend server.
4. **Verify Outputs**
   - Confirm the exporter printed a non-zero `features_exported` count and wrote both `.geojson` and `.html`.

## Anti-Patterns

- **NEVER** pass unverified or `NULL`/`0,0` coordinates into GeoJSON — `fitBounds` will zoom into the Atlantic Ocean (`0°N, 0°E`).
- **NEVER** export 200,000+ raw points into an inline HTML file without filtering by `cve_ent`, `cve_mun`, SCIAN class, or `LIMIT` — keep inline interactive maps crisp (typically `<= 5,000` features or pre-aggregated clusters).
- **NEVER** embed Google Maps or Mapbox tokens in generated HTML — CARTO Dark Matter + MapLibre GL JS requires zero API keys.
