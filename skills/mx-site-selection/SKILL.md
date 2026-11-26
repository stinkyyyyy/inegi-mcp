---
name: mx-site-selection
description: >-
  Score Mexican cities, municipalities, and micro-zones for opening a business or
  branch using INEGI Censo 2020 ITER purchasing-power proxies, DENUE competitor
  saturation, SCIAN taxonomy, and SAKBÉ logistics corridors. Activate when a user
  asks where to open a store, restaurant, clinic, office, warehouse, or franchise
  in Mexico, or asks for TAM/catchment/competitor-density analysis.
license: MIT
---

# Mexico Site Selection (`mx-site-selection`)

Turn `inegi-mcp` into a zero-hallucination location-intelligence engine across all 2,475 Mexican municipalities and 5.5M DENUE establishments.

## When to Activate

- User asks where in Mexico (or which neighborhood/municipality of a city) to open a business, clinic, coffee shop, retail store, gym, or warehouse.
- User asks for competitor saturation, catchment-area demographics, or "businesses per 10,000 residents".
- User wants to rank candidate Mexican cities by purchasing power + low competition.

## Workflow

1. **Resolve Candidate Geographies**
   - Call `inegi_resolve_geography(query, level="municipality")` for each target city/metro area (e.g., `"Monterrey, NL"`, `"San Pedro Garza García, NL"`, `"Guadalajara, Jal"`).
   - Capture exact `cvegeo` (5-digit `cve_ent + cve_mun`), `cve_ent`, `cve_mun`, `latitud`, `longitud`, and baseline `pob_total`.
2. **Map SCIAN Competitors vs. Anchors**
   - Call `inegi_search_catalog(query=business_type, catalog="scian")`.
   - Separate **direct competitors** (exact 6-digit `codigo_act`, e.g., `722515` for coffee shops) from **demand anchors / adjacent traffic drivers** (e.g., `611311` universities, `522110` banks, `462111` supermarkets).
3. **Load Bulk Data into DuckDB (Zero Token)**
   - Call `inegi_load_survey(dataset="censo_2020", state=cve_ent)` for each target state.
   - Call `inegi_load_survey(dataset="denue", state=cve_ent)` (or `scian_sector=...` for multi-state national comparisons).
4. **Compute Opportunity & Saturation Score via `inegi_sql_query`**
   - Always read [the ITER purchasing-power column reference](./references/iter-purchasing-power-columns.md) if you need vertical-specific census columns.
   - Run a single DuckDB SQL query combining municipal ITER totals (`LOC = '0000' AND MUN != '000'`) with `denue_bulk`:
     ```sql
     WITH iter AS (
         SELECT lpad(CAST(ENTIDAD AS VARCHAR), 2, '0') || lpad(CAST(MUN AS VARCHAR), 3, '0') AS cvegeo,
                NOM_MUN,
                TRY_CAST(POBTOT AS DOUBLE) AS pob,
                TRY_CAST(GRAPROES AS DOUBLE) AS escolaridad_anios,
                TRY_CAST(VPH_AUTOM AS DOUBLE) / NULLIF(TRY_CAST(TVIVHAB AS DOUBLE), 0) AS pct_auto,
                TRY_CAST(VPH_INTER AS DOUBLE) / NULLIF(TRY_CAST(TVIVHAB AS DOUBLE), 0) AS pct_internet,
                TRY_CAST(POCUPADA AS DOUBLE) / NULLIF(TRY_CAST(POBTOT AS DOUBLE), 0) AS emp_ratio
         FROM censo_iter_19
         WHERE lpad(CAST(MUN AS VARCHAR), 3, '0') != '000'
           AND lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'
     ),
     comp AS (
         SELECT lpad(CAST(cve_ent AS VARCHAR), 2, '0') || lpad(CAST(cve_mun AS VARCHAR), 3, '0') AS cvegeo,
                count(*) AS total_competidores,
                sum(CASE WHEN per_ocu IN ('0 a 5 personas', '6 a 10 personas') THEN 1 ELSE 0 END) AS micro_small,
                sum(CASE WHEN raz_social IS NOT NULL AND trim(raz_social) != '' THEN 1 ELSE 0 END) AS corporate_entities
         FROM denue_bulk
         WHERE CAST(codigo_act AS VARCHAR) LIKE '722515%'
         GROUP BY 1
     )
     SELECT i.cvegeo, i.NOM_MUN,
            round(i.pob, 0) AS poblacion,
            round(i.escolaridad_anios, 2) AS escolaridad,
            round(i.pct_auto * 100, 1) AS pct_auto,
            round(i.pct_internet * 100, 1) AS pct_internet,
            coalesce(c.total_competidores, 0) AS competidores,
            round(coalesce(c.total_competidores, 0) * 10000.0 / NULLIF(i.pob, 0), 2) AS comp_por_10k_hab,
            coalesce(c.corporate_entities, 0) AS cadenas_o_sa
     FROM iter i
     LEFT JOIN comp c ON c.cvegeo = i.cvegeo
     WHERE i.pob >= 50000
     ORDER BY i.pct_internet DESC, comp_por_10k_hab ASC
     LIMIT 15;
     ```
5. **Micro-Radius Catchment & Logistics Check**
   - For shortlisted coordinates `(lat, lon)`, run `inegi_denue_search` or `haversine_m()` ring counts at `500m`, `1500m`, and `5000m`.
   - For multi-site or warehouse/distribution playbooks, call `inegi_route_sakbe` between candidate sites and supplier/airport hubs.

## Anti-Patterns

- **NEVER** `SUM(POBTOT)` over `censo_iter_*` without filtering `lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'` (or excluding `'0000'`/`'9998'`/`'9999'` summary rows) — ITER files include state (`MUN='000'`) and municipality (`LOC='0000'`) rollup rows alongside individual localities, causing 2x–3x double counting.
- **NEVER** cast ITER columns with plain `CAST(col AS INT)` — confidentiality-suppressed cells contain `'*'` or `'N/D'`. Always use `TRY_CAST(col AS DOUBLE)`.
- **NEVER** rank markets on raw `POBTOT` alone — a huge low-income municipality often loses to a smaller high-affluence municipality (`GRAPROES`, `VPH_AUTOM`, `VPH_PC`, `VPH_INTER`) depending on ticket size.
- **NEVER** guess SCIAN codes from memory — always verify via `inegi_search_catalog(catalog="scian")`.
