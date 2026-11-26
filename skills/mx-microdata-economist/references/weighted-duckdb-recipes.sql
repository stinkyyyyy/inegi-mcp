-- Ready-to-run DuckDB SQL recipes for INEGI survey microdata & Censos Económicos.
-- Replace table names with exact loaded names from `inegi_describe_table()`.

-- ============================================================================
-- 1. ENIGH: Weighted Monthly Household Income Deciles + Palma / 90:10 Ratio
-- ============================================================================
WITH hh AS (
    SELECT TRY_CAST(ing_cor AS DOUBLE) / 3.0 AS monthly_ing_cor,
           TRY_CAST(gasto_mon AS DOUBLE) / 3.0 AS monthly_gasto_mon,
           TRY_CAST(factor AS DOUBLE) AS w
    FROM enigh_latest_concentradohogar
    WHERE TRY_CAST(factor AS DOUBLE) > 0
),
ranked AS (
    SELECT *,
           sum(w) OVER (ORDER BY monthly_ing_cor ASC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
           sum(w) OVER () AS total_w
    FROM hh
),
deciles AS (
    SELECT least(10, greatest(1, CAST(ceil((cum_w / total_w) * 10.0) AS INT))) AS decile,
           monthly_ing_cor,
           monthly_gasto_mon,
           w
    FROM ranked
)
SELECT decile,
       count(*) AS sample_households,
       round(sum(w), 0) AS expanded_households,
       round(sum(monthly_ing_cor * w) / sum(w), 2) AS avg_monthly_income_mxn,
       round(sum(monthly_gasto_mon * w) / sum(w), 2) AS avg_monthly_spend_mxn
FROM deciles
GROUP BY decile
ORDER BY decile;


-- ============================================================================
-- 2. ENOE: State Labor Force, Unemployment & Informality Rate (TIL1)
-- ============================================================================
SELECT lpad(CAST(ent AS VARCHAR), 2, '0') AS cve_ent,
       count(*) AS sample_persons_15plus,
       round(sum(CASE WHEN TRY_CAST(clase1 AS INT) = 1 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END), 0) AS pea,
       round(sum(CASE WHEN TRY_CAST(clase2 AS INT) = 1 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END), 0) AS ocupados,
       round(
           100.0 * sum(CASE WHEN TRY_CAST(clase2 AS INT) = 2 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END)
           / NULLIF(sum(CASE WHEN TRY_CAST(clase1 AS INT) = 1 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END), 0),
           2
       ) AS tasa_desocupacion_pct,
       round(
           100.0 * sum(CASE WHEN TRY_CAST(clase2 AS INT) = 1 AND TRY_CAST(emp_ppal AS INT) = 1 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END)
           / NULLIF(sum(CASE WHEN TRY_CAST(clase2 AS INT) = 1 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END), 0),
           2
       ) AS tasa_informalidad_til1_pct,
       round(
           sum(CASE WHEN TRY_CAST(clase2 AS INT) = 1 AND TRY_CAST(ingocup AS DOUBLE) > 0 THEN TRY_CAST(ingocup AS DOUBLE) * TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END)
           / NULLIF(sum(CASE WHEN TRY_CAST(clase2 AS INT) = 1 AND TRY_CAST(ingocup AS DOUBLE) > 0 THEN TRY_CAST(fac_tri AS DOUBLE) ELSE 0 END), 0),
           2
       ) AS avg_monthly_labor_income_mxn
FROM enoe_latest_sdem
WHERE TRY_CAST(eda AS INT) BETWEEN 15 AND 98
  AND lpad(CAST(r_def AS VARCHAR), 2, '0') = '00'
  AND CAST(c_res AS VARCHAR) IN ('1', '3')
GROUP BY 1
ORDER BY tasa_informalidad_til1_pct DESC;


-- ============================================================================
-- 3. Censos Económicos: Value Added & Wage per Worker by 2-Digit SCIAN Sector
-- ============================================================================
SELECT substr(trim(CAST(CODIGO AS VARCHAR)), 1, 2) AS sector_scian,
       sum(TRY_CAST(UE AS DOUBLE)) AS unidades_economicas,
       sum(TRY_CAST(H001A AS DOUBLE)) AS personal_ocupado,
       round(sum(TRY_CAST(A131A AS DOUBLE)) / NULLIF(sum(TRY_CAST(H001A AS DOUBLE)), 0), 2) AS valor_agregado_por_trabajador,
       round(sum(TRY_CAST(J000A AS DOUBLE)) / NULLIF(sum(TRY_CAST(H001A AS DOUBLE)), 0), 2) AS remuneracion_por_trabajador
FROM ce_2024
WHERE length(trim(CAST(CODIGO AS VARCHAR))) = 2
  AND (ENTIDAD IS NULL OR lpad(CAST(ENTIDAD AS VARCHAR), 2, '0') = '00')
GROUP BY 1
ORDER BY valor_agregado_por_trabajador DESC NULLS LAST;
