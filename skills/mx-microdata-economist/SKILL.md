---
name: mx-microdata-economist
description: >-
  Run statistically valid, expansion-weighted DuckDB SQL analyses over INEGI survey
  microdata (ENIGH income/spending, ENOE employment/informality, ENVIPE crime/cifra
  negra) and Censos Económicos. Activate when a user asks about Mexican household
  income deciles, Gini/inequality, informal labor rates, wages, crime rates, or
  sector productivity/value-added from INEGI surveys.
license: MIT
---

# Mexico Microdata Economist (`mx-microdata-economist`)

INEGI's flagship surveys (`ENIGH`, `ENOE`, `ENVIPE`) are **stratified probabilistic sample surveys**, not full censuses. Unweighted `AVG()` or `COUNT(*)` produces biased numbers. Always apply the survey's expansion factor and universe filters.

## When to Activate

- User asks for income distribution, deciles, spending shares, or poverty/inequality metrics in Mexico (**ENIGH**).
- User asks for labor force participation, informality (`TIL1`), wages, or hours worked by demographic/state (**ENOE**).
- User asks for victimization rates, perception of insecurity, or *cifra negra* unreported crime (**ENVIPE**).
- User asks for value added, gross production, remunerations, or capital intensity by SCIAN industry (**Censos Económicos**).

## Workflow

1. **Load the Survey into DuckDB**
   - Call `inegi_load_survey(dataset="enigh" | "enoe" | "envipe" | "censos_economicos")` (or discover specific historical editions with `inegi_discover_datasets(category="microdatos")` + `inegi_ingest_dataset`).
2. **Inspect Schemas & Official Variable Dictionaries**
   - Call `inegi_describe_table()` to list loaded tables.
   - Call `inegi_describe_table(table_name=..., column_search=...)` so you inspect `_data_dictionaries` descriptions before referencing cryptic column codes.
3. **Apply Mandatory Survey Weights & Universe Filters**

| Survey | Core Table(s) | Mandatory Weight | Time Base & Universe Filter |
| :--- | :--- | :--- | :--- |
| **ENIGH** | `concentradohogar`, `hogares`, `viviendas`, `ingresos`, `gastos` | `factor` | `ing_cor` & `gasto_mon` are **quarterly MXN** (divide by `3.0` for monthly). Join keys: `(folioviv, foliohog)`. |
| **ENOE** | `sdem`, `coe1`, `coe2` | `fac_tri` (quarterly) or `fac_men` (monthly) | Official 15+ resident universe: `TRY_CAST(eda AS INT) >= 15 AND lpad(CAST(r_def AS VARCHAR), 2, '0') = '00' AND CAST(c_res AS VARCHAR) IN ('1', '3')`. `clase1 = 1` (PEA), `clase2 = 1` (employed), `emp_ppal = 1` (informal). |
| **ENVIPE** | `tper_vic1`, `tper_vic2`, `tmod_vic`, `thogar` | `fac_hog` (households), `fac_ele` (18+ person), `fac_del` (crime events) | Use `fac_ele` for insecurity perception; `fac_del` for total crimes & *cifra negra*. |
| **Censos Económicos** | `ce_...` | None (census universe) | Use `UE` (economic units), `H001A` (employed persons), `J000A` (remunerations), `A111A` (gross output), `A131A` (census value added). Check `_data_dictionaries` for units (often thousands of MXN). |

4. **Execute Weighted DuckDB SQL**
   - Read [weighted DuckDB SQL recipes](./references/weighted-duckdb-recipes.sql) for exact decile, informality, *cifra negra*, and productivity queries.
   - Always return **both** the expanded population estimate (`SUM(weight)`) and unweighted sample count (`COUNT(*)`) so precision and small-cell caveats are transparent.

## Anti-Patterns

- **NEVER** compute `AVG(ing_cor)` or `COUNT(*)` on `ENIGH`, `ENOE`, or `ENVIPE` without weighting by `factor` / `fac_tri` / `fac_ele` / `fac_del`.
- **NEVER** forget to divide ENIGH `ing_cor` / `gasto_mon` by `3.0` when comparing against monthly ENOE `ingocup`.
- **NEVER** sum `sdem` rows in ENOE without filtering `r_def = '00'` (completed interview) and `c_res IN ('1', '3')` (definitive/new resident) and `eda >= 15` (working-age cutoff).
- **NEVER** report weighted estimates for a tiny subgroup where unweighted sample `COUNT(*) < 30` without flagging high sampling variance.
