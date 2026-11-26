"""One-call curated dataset loaders for INEGI's flagship bulk surveys and directories."""

from __future__ import annotations

import re
from typing import Any, Literal

from inegi_mcp.catalogs.geo import GeoCatalog
from inegi_mcp.clients.descarga_masiva import DescargaMasivaClient
from inegi_mcp.errors import InegiError
from inegi_mcp.storage.duckdb_engine import DuckDBEngine, sanitize_identifier
from inegi_mcp.storage.ingestor import ArchiveIngestor

SurveyName = Literal[
    "censo_2020",
    "denue",
    "enigh",
    "enoe",
    "envipe",
    "censos_economicos",
]

SURVEY_GUIDANCE: dict[str, dict[str, Any]] = {
    "censo_2020": {
        "description": "Censo de Población y Vivienda 2020 — Principales resultados por localidad (ITER).",
        "key_columns": ["ENTIDAD", "MUN", "LOC", "NOM_LOC", "POBTOT", "GRAPROES", "PEA", "VPH_INTER"],
        "notes": "Cells suppressed for confidentiality contain '*' or 'N/D'; use TRY_CAST(col AS DOUBLE) in SQL aggregations. Summary rows have MUN='000' (state) or LOC='0000' (municipality total).",
    },
    "denue": {
        "description": "Directorio Estadístico Nacional de Unidades Económicas (DENUE) — ~5.5M businesses.",
        "key_columns": ["id", "nom_estab", "raz_social", "codigo_act", "nombre_act", "per_ocu", "cve_ent", "cve_mun", "latitud", "longitud"],
        "notes": "Loaded slices are combined automatically in the unified SQL view `denue_bulk`.",
    },
    "enigh": {
        "description": "Encuesta Nacional de Ingresos y Gastos de los Hogares (ENIGH Nueva Serie).",
        "key_columns": ["folioviv", "foliohog", "factor", "upm", "est_dis", "ing_cor", "gasto_mon", "ubica_geo"],
        "notes": "IMPORTANT: ENIGH is a probabilistic sample survey — always multiply/weight sums and averages by `factor` (e.g. SUM(ing_cor * factor) / SUM(factor)).",
    },
    "enoe": {
        "description": "Encuesta Nacional de Ocupación y Empleo (ENOE 15 años y más).",
        "key_columns": ["ent", "mun", "clase1", "clase2", "emp_ppal", "ingocup", "fac_tri", "fac_men"],
        "notes": "IMPORTANT: Use expansion weight `fac_tri` (quarterly) or `fac_men` (monthly) when computing population-level labor estimates.",
    },
    "envipe": {
        "description": "Encuesta Nacional de Victimización y Percepción sobre Seguridad Pública (ENVIPE).",
        "key_columns": ["cve_ent", "fac_hog", "fac_ele", "fac_del", "ap4_3_1", "bp1_1"],
        "notes": "IMPORTANT: Use `fac_hog` for household tables, `fac_ele` for selected-person perception, and `fac_del` for crime incidence.",
    },
    "censos_economicos": {
        "description": "Censos Económicos (UE, personal ocupado, remuneraciones, producción bruta, valor agregado).",
        "key_columns": ["ENTIDAD", "MUNICIPIO", "CODIGO", "UE", "H001A", "J000A", "M000A", "A111A", "A131A"],
        "notes": "Inspect `_data_dictionaries` via `inegi_describe_table` for exact variable definitions (`A111A`, `A131A`, etc.).",
    },
}


class CuratedDatasetLoader:
    """Resolves and ingests flagship INEGI datasets into DuckDB with methodology metadata."""

    def __init__(
        self,
        *,
        engine: DuckDBEngine,
        ingestor: ArchiveIngestor,
        descarga: DescargaMasivaClient,
        geo: GeoCatalog,
    ) -> None:
        self.engine = engine
        self.ingestor = ingestor
        self.descarga = descarga
        self.geo = geo

    async def load(
        self,
        dataset: SurveyName,
        *,
        state: str | None = None,
        scian_sector: str | None = None,
        year: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        if dataset == "censo_2020":
            return await self._load_censo_2020(state=state, force_refresh=force_refresh)
        if dataset == "denue":
            return await self._load_denue(
                state=state, scian_sector=scian_sector, force_refresh=force_refresh
            )
        if dataset == "censos_economicos":
            return await self._load_censos_economicos(year=year, force_refresh=force_refresh)
        if dataset in ("enigh", "enoe", "envipe"):
            return await self._load_household_survey(dataset, year=year, force_refresh=force_refresh)
        raise InegiError(f"Unsupported curated dataset '{dataset}'.")

    async def _resolve_state_code(self, state: str | None) -> str:
        if not state or state.strip() in ("00", "nacional", "mexico", "all"):
            return "00"
        res = await self.geo.resolve(state, level="state")
        if res.get("resolved_state"):
            return str(res["resolved_state"]).zfill(2)
        raise InegiError(f"Could not resolve Mexican state '{state}'.")

    async def _load_censo_2020(
        self, *, state: str | None = None, force_refresh: bool = False
    ) -> dict[str, Any]:
        ent = await self._resolve_state_code(state)
        url = (
            f"https://www.inegi.org.mx/contenidos/programas/ccpv/2020/datosabiertos/iter/"
            f"iter_{ent}_cpv2020_csv.zip"
        )
        dataset_id = f"censo_2020_iter_{ent}"
        prefix = f"censo_iter_{ent}"
        result = await self.ingestor.ingest_zip_url(
            url,
            dataset_id=dataset_id,
            program="CCPV 2020 ITER",
            period="2020",
            table_prefix=prefix,
            force=force_refresh,
            notes=SURVEY_GUIDANCE["censo_2020"]["notes"],
        )
        result["guidance"] = SURVEY_GUIDANCE["censo_2020"]
        return result

    async def _load_denue(
        self,
        *,
        state: str | None = None,
        scian_sector: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        if scian_sector:
            sec = scian_sector.strip().replace("_", "-")
            # Normalize sector slug for DENUE filename (e.g. 31-33 -> 31-33, 72 -> 72)
            url = f"https://www.inegi.org.mx/contenidos/masiva/denue/denue_00_{sec}_csv.zip"
            period = "latest"
            try:
                discovered = await self.descarga.discover(
                    "", category="denue", format_filter="csv", max_results=30
                )
                for item in discovered:
                    if f"denue_00_{sec}_" in item["download_url"]:
                        url = item["download_url"]
                        period = item["period"] or period
                        break
            except Exception:
                pass
            slice_slug = sanitize_identifier(f"sec_{sec}")
            dataset_id = f"denue_{slice_slug}"
            prefix = f"denue_slice_{slice_slug}"
        else:
            ent = await self._resolve_state_code(state)
            if ent == "00":
                raise InegiError(
                    "Provide either `state` (e.g., '19', 'Monterrey', 'CDMX') or `scian_sector` "
                    "(e.g., '72', '46') when loading bulk DENUE so we don't pull the multi-GB full dump."
                )
            url = f"https://www.inegi.org.mx/contenidos/masiva/denue/denue_{ent}_csv.zip"
            period = "latest"
            try:
                discovered = await self.descarga.discover(
                    "", category="denue", format_filter="csv", max_results=60
                )
                for item in discovered:
                    if f"denue_{ent}_" in item["download_url"]:
                        url = item["download_url"]
                        period = item["period"] or period
                        break
            except Exception:
                pass
            slice_slug = f"ent_{ent}"
            dataset_id = f"denue_{slice_slug}"
            prefix = f"denue_slice_{slice_slug}"

        result = await self.ingestor.ingest_zip_url(
            url,
            dataset_id=dataset_id,
            program="DENUE",
            period=period,
            table_prefix=prefix,
            force=force_refresh,
            notes=SURVEY_GUIDANCE["denue"]["notes"],
        )
        self._refresh_denue_bulk_view()
        result["unified_view"] = "denue_bulk"
        result["guidance"] = SURVEY_GUIDANCE["denue"]
        return result

    def _refresh_denue_bulk_view(self) -> None:
        slices = self.engine.query_internal(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main'
              AND table_type = 'BASE TABLE'
              AND table_name LIKE 'denue_slice_%'
            ORDER BY table_name
            """
        )
        if not slices:
            return
        union_sql = " UNION ALL BY NAME ".join(
            f'SELECT * FROM "{row["table_name"]}"' for row in slices
        )
        self.engine.execute_internal(f"CREATE OR REPLACE VIEW denue_bulk AS {union_sql}")

    async def _load_censos_economicos(
        self, *, year: str | None = None, force_refresh: bool = False
    ) -> dict[str, Any]:
        target_year = year or "2024"
        url = (
            f"https://www.inegi.org.mx/contenidos/programas/ce/{target_year}/datosabiertos/"
            f"conjunto_de_datos_ce_nac_{target_year}_csv.zip"
        )
        period = target_year
        try:
            items = await self.descarga.discover(
                "Censos Economicos",
                category="all",
                format_filter="csv",
                year=year,
                max_results=20,
            )
            for item in items:
                if "conjunto_de_datos_ce" in item["download_url"].lower():
                    url = item["download_url"]
                    period = item["period"] or period
                    break
        except Exception:
            pass

        result = await self.ingestor.ingest_zip_url(
            url,
            dataset_id=f"censos_economicos_{period}",
            program="Censos Económicos",
            period=period,
            table_prefix=f"ce_{sanitize_identifier(period)}",
            force=force_refresh,
            notes=SURVEY_GUIDANCE["censos_economicos"]["notes"],
        )
        result["guidance"] = SURVEY_GUIDANCE["censos_economicos"]
        return result

    async def _load_household_survey(
        self,
        survey: Literal["enigh", "enoe", "envipe"],
        *,
        year: str | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        # Discover newest archive via Descarga Masiva (CSV preferred, DBF fallback)
        candidates: list[dict[str, Any]] = []
        try:
            candidates = await self.descarga.discover(
                survey,
                category="microdatos",
                year=year,
                max_results=30,
            )
        except Exception:
            candidates = []

        # Prefer CSV over DBF, newest period first
        data_candidates = [
            c
            for c in candidates
            if c["format"] in ("csv", "dbf")
            and "fd_" not in c["download_url"].lower()
            and "doc" not in c["download_url"].lower()
        ]
        data_candidates.sort(
            key=lambda c: (
                0 if c["format"] == "csv" else 1,
                -_extract_year_num(c.get("period") or c.get("download_url", "")),
            )
        )

        if data_candidates:
            chosen = data_candidates[0]
            url = chosen["download_url"]
            period = chosen.get("period") or year or "latest"
        else:
            # Verified canonical fallback URLs
            if survey == "enigh":
                yr = year or "2022"
                url = f"https://www.inegi.org.mx/contenidos/programas/enigh/nc/{yr}/datosabiertos/conjunto_de_datos_enigh_ns_{yr}_csv.zip"
                period = yr
            elif survey == "enoe":
                yr = year or "2026"
                url = f"https://www.inegi.org.mx/contenidos/programas/enoe/15ymas/datosabiertos/{yr}/conjunto_de_datos_enoe_{yr}_2t_csv.zip"
                period = f"{yr}-2T"
            else:
                yr = year or "2024"
                url = f"https://www.inegi.org.mx/contenidos/programas/envipe/{yr}/datosabiertos/conjunto_de_datos_envipe_{yr}_csv.zip"
                period = yr

        period_slug = sanitize_identifier(period)
        result = await self.ingestor.ingest_zip_url(
            url,
            dataset_id=f"{survey}_{period_slug}",
            program=survey.upper(),
            period=period,
            table_prefix=f"{survey}_{period_slug}",
            force=force_refresh,
            notes=SURVEY_GUIDANCE[survey]["notes"],
        )
        result["guidance"] = SURVEY_GUIDANCE[survey]
        return result


def _extract_year_num(text: str) -> int:
    matches = re.findall(r"(20\d{2}|19\d{2})", text or "")
    return int(matches[-1]) if matches else 0
