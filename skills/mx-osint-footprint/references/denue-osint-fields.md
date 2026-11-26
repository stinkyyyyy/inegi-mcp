# DENUE OSINT Field Guide & SQL Queries

## High-Signal Columns in `denue_bulk`

| Column | Meaning | OSINT Use |
| :--- | :--- | :--- |
| `clee` | Clave Estadística Empresarial | Persistent establishment key across DENUE releases |
| `nom_estab` | Commercial / signage name | Public store, plant, or branch name |
| `raz_social` | Registered legal entity (`S.A. de C.V.`, `S. de R.L.`) | Pivot across sister brands, CEDIS warehouses & corporate HQs |
| `codigo_act` / `nombre_act` | 6-digit SCIAN code & label | Separates retail vs warehouse (`493111`) vs HQ (`55`) vs factory |
| `per_ocu` | Employment bracket (7 strata) | Headcount `[min, mid, max]` estimation |
| `nomb_asent` / `nom_CenCom` | Colonia & Shopping/Industrial Center | Maps tenants sharing an industrial park or plaza |
| `tipoCenCom` | Center type (e.g., `PARQUE INDUSTRIAL`, `PLAZA COMERCIAL`) | Filters industrial tenants vs retail mall tenants |
| `telefono`, `correoelec`, `www` | Public directory contacts | Seed domains & corporate contact verification |
| `fecha_alta` | Date added to DENUE (`YYYY-MM`) | Tracks year-by-year expansion velocity |
| `latitud`, `longitud` | Exact decimal coordinates | Spatial clustering & GeoJSON export via `mx-geo-viz` |

## 1. Two-Hop Corporate Footprint + Headcount Rollup

```sql
WITH target AS (
    SELECT nom_estab, raz_social, codigo_act, nombre_act, per_ocu,
           cve_ent, entidad, municipio, nomb_asent, nom_CenCom,
           www, fecha_alta,
           TRY_CAST(latitud AS DOUBLE) AS lat,
           TRY_CAST(longitud AS DOUBLE) AS lon,
           CASE per_ocu
               WHEN '0 a 5 personas' THEN 1
               WHEN '6 a 10 personas' THEN 6
               WHEN '11 a 30 personas' THEN 11
               WHEN '31 a 50 personas' THEN 31
               WHEN '51 a 100 personas' THEN 51
               WHEN '101 a 250 personas' THEN 101
               WHEN '251 y más personas' THEN 251
               ELSE 0
           END AS emp_min,
           CASE per_ocu
               WHEN '0 a 5 personas' THEN 3
               WHEN '6 a 10 personas' THEN 8
               WHEN '11 a 30 personas' THEN 20
               WHEN '31 a 50 personas' THEN 40
               WHEN '51 a 100 personas' THEN 75
               WHEN '101 a 250 personas' THEN 175
               WHEN '251 y más personas' THEN 350
               ELSE 0
           END AS emp_mid
    FROM denue_bulk
    WHERE norm_txt(raz_social) LIKE '%femco%'
       OR norm_txt(nom_estab) LIKE '%oxxo%'
)
SELECT entidad, codigo_act, nombre_act,
       count(*) AS sites,
       sum(emp_min) AS est_emp_min,
       sum(emp_mid) AS est_emp_mid
FROM target
GROUP BY 1, 2, 3
ORDER BY est_emp_mid DESC;
```

## 2. Industrial Park Tenant Roster

```sql
SELECT nom_CenCom, nom_estab, raz_social, codigo_act, nombre_act, per_ocu, www, fecha_alta
FROM denue_bulk
WHERE norm_txt(tipoCenCom) LIKE '%parque industrial%'
  AND norm_txt(nom_CenCom) LIKE '%finsa%'
ORDER BY CASE per_ocu
    WHEN '251 y más personas' THEN 1
    WHEN '101 a 250 personas' THEN 2
    WHEN '51 a 100 personas' THEN 3
    ELSE 4
END, nom_estab;
```
