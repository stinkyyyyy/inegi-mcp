---
name: mx-osint-footprint
description: >-
  Map corporate branch networks, legal entities (razón social), warehouses,
  industrial park tenants, headcount estimates, and expansion cohorts in Mexico
  using INEGI DENUE bulk datasets. Activate when a user asks about a company's
  physical footprint in Mexico, supply-chain mapping, Tier-1 industrial clusters,
  or commercial OSINT across states and SCIAN sectors.
license: MIT
---

# Mexico Corporate & Supply-Chain OSINT (`mx-osint-footprint`)

Map any company, holding group, industrial park, or supply-chain cluster across Mexico using two-hop legal-entity (`raz_social`) pivots in `inegi-mcp`.

## When to Activate

- User asks where a company operates in Mexico (plants, branches, CEDIS warehouses, HQs).
- User wants to map sister brands sharing the same `raz_social` legal entity.
- User asks who occupies an industrial park (`Parque Industrial...`) or supply-chain corridor (e.g., Monterrey–Saltillo–Bajío automotive or electronics).
- User wants headcount estimates or recent expansion cohorts (`fecha_alta`) for a target sector or competitor.

## Workflow

1. **Load Target DENUE Slices into DuckDB**
   - For a regional/corridor investigation, call `inegi_load_survey(dataset="denue", state=cve_ent)` for each relevant state (all loaded slices merge automatically into the `denue_bulk` view!).
   - For a nationwide sector sweep (e.g., logistics `48-49` or manufacturing `31-33`), pass `scian_sector=...`.
2. **Two-Hop Entity Pivot (`nom_estab` → `raz_social`)**
   - Hop 1: Search the public trade name via `norm_txt(nom_estab) LIKE '%brand%'` to discover exact legal entity strings (`raz_social`).
   - Hop 2: Query `norm_txt(raz_social) LIKE '%legal_entity%'` across `denue_bulk` to reveal sister retail banners, manufacturing plants (`31-33`), distribution centers (`493111`), and corporate offices (`55`).
3. **Estimate Headcount Range from `per_ocu`**
   - INEGI reports employment in 7 standard strata (`per_ocu`). Convert brackets to `[min, midpoint, max]` headcount bounds:
     - `'0 a 5 personas'` → `[1, 3, 5]`
     - `'6 a 10 personas'` → `[6, 8, 10]`
     - `'11 a 30 personas'` → `[11, 20, 30]`
     - `'31 a 50 personas'` → `[31, 40, 50]`
     - `'51 a 100 personas'` → `[51, 75, 100]`
     - `'101 a 250 personas'` → `[101, 175, 250]`
     - `'251 y más personas'` → `[251, 350, 500]`
4. **Extract Industrial Clusters, Contacts & Growth Cohorts**
   - Check [the DENUE OSINT field guide](./references/denue-osint-fields.md) for ready-to-run SQL queries covering `nom_CenCom` (industrial parks/malls), `fecha_alta` cohorts, `clee`, and public `www`/`telefono`/`correoelec` fields.
5. **Cross-Verify Externally (Optional)**
   - Once DENUE yields exact `raz_social`, `www`, and plant locations, cross-check news, LinkedIn, or registries with `agent-reach` or `exa-search` if deeper ownership context is needed.

## Anti-Patterns

- **NEVER** match only `nom_estab` — large Mexican conglomerates run multiple retail/industrial brands under one `raz_social` (or use `raz_social` only for plants/warehouses with empty/different `nom_estab`).
- **NEVER** treat `per_ocu` midpoint estimates as exact payroll headcount — always report `[est_min, est_mid, est_max]` as bracket-derived estimates.
- **NEVER** assume DENUE covers informal street vendors or private home-based freelancers; DENUE captures fixed-site economic units registered in INEGI directories.
