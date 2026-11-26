# Censo 2020 ITER Purchasing-Power & Vertical Reference

In INEGI `censo_iter_{ent}` tables, every row at `lpad(CAST(MUN AS VARCHAR), 3, '0') != '000' AND lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'` gives the clean municipality-level aggregate.

## Key Mnemonics by Vertical

| Vertical | Primary Demand Columns | Affluence / Infrastructure Proxies |
| :--- | :--- | :--- |
| **Retail / F&B / Coffee** | `POBTOT`, `P_18A24`, `P_25A59`, `POCUPADA` | `GRAPROES` (schooling years), `VPH_AUTOM / TVIVHAB`, `VPH_INTER / TVIVHAB` |
| **Tech / E-commerce / SaaS** | `P_15YMAS`, `PEA`, `POCUPADA` | `VPH_PC / TVIVHAB`, `VPH_INTER / TVIVHAB`, `VPH_CEL / TVIVHAB` |
| **Healthcare / Clinics / Pharma** | `POBTOT`, `P_60YMAS`, `P_0A4`, `PSINDER` (uninsured), `PDER_SS` | `PDER_IMSS` vs private capacity (`PSINDER` + high `GRAPROES`) |
| **Education / EdTech** | `P_3A5`, `P_6A11`, `P_12A14`, `P_15A17`, `P_18A24` | `P18YM_PB` (post-basic schooling), `VPH_PC`, `VPH_INTER` |
| **Auto / Logistics / Industrial** | `TVIVHAB`, `POCUPADA` | `VPH_AUTOM / TVIVHAB`, `VPH_MOTO / TVIVHAB`, SAKBÉ highway distance |
| **Housing / Real Estate** | `TVIVHAB`, `VIVPAR_DES` (vacant dwellings), `PROM_HNV` | `VPH_PISOTI` (dirt floor — lower values = higher SES), `VPH_DRENAJ`, `VPH_AGUADV` |

## Composite Opportunity Index Query (Normalized 0–100)

```sql
WITH base AS (
    SELECT lpad(CAST(ENTIDAD AS VARCHAR), 2, '0') || lpad(CAST(MUN AS VARCHAR), 3, '0') AS cvegeo,
           NOM_MUN,
           TRY_CAST(POBTOT AS DOUBLE) AS pob,
           TRY_CAST(GRAPROES AS DOUBLE) AS esc,
           TRY_CAST(VPH_AUTOM AS DOUBLE) / NULLIF(TRY_CAST(TVIVHAB AS DOUBLE), 0) AS auto_rate,
           TRY_CAST(VPH_INTER AS DOUBLE) / NULLIF(TRY_CAST(TVIVHAB AS DOUBLE), 0) AS net_rate
    FROM censo_iter_19
    WHERE lpad(CAST(MUN AS VARCHAR), 3, '0') != '000'
      AND lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000'
      AND TRY_CAST(POBTOT AS DOUBLE) >= 25000
),
comp AS (
    SELECT lpad(CAST(cve_ent AS VARCHAR), 2, '0') || lpad(CAST(cve_mun AS VARCHAR), 3, '0') AS cvegeo,
           count(*) AS comp_cnt
    FROM denue_bulk
    WHERE CAST(codigo_act AS VARCHAR) LIKE '722515%'
    GROUP BY 1
),
joined AS (
    SELECT b.*, coalesce(c.comp_cnt, 0) AS comp_cnt,
           coalesce(c.comp_cnt, 0) * 10000.0 / NULLIF(b.pob, 0) AS comp_per_10k
    FROM base b
    LEFT JOIN comp c ON c.cvegeo = b.cvegeo
)
SELECT cvegeo, NOM_MUN, round(pob, 0) AS pob, comp_cnt, round(comp_per_10k, 2) AS comp_per_10k,
       round(
           40 * (esc / max(esc) OVER ()) +
           30 * (auto_rate / max(auto_rate) OVER ()) +
           30 * (1.0 - comp_per_10k / NULLIF(max(comp_per_10k) OVER (), 0)),
           1
       ) AS opportunity_score
FROM joined
ORDER BY opportunity_score DESC
LIMIT 15;
```
