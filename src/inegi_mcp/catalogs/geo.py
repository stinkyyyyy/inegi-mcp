"""Zero-token INEGI Marco Geoestadístico (wscatgeo/v2) resolver + DuckDB cache."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import quote

from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine

WSCATGEO_BASE = "https://gaia.inegi.org.mx/wscatgeo/v2"

STATE_ALIASES: dict[str, str] = {
    "ags": "01",
    "aguascalientes": "01",
    "bc": "02",
    "baja california": "02",
    "bcs": "03",
    "baja california sur": "03",
    "camp": "04",
    "campeche": "04",
    "coah": "05",
    "coahuila": "05",
    "coahuila de zaragoza": "05",
    "col": "06",
    "colima": "06",
    "chis": "07",
    "chiapas": "07",
    "chih": "08",
    "chihuahua": "08",
    "cdmx": "09",
    "df": "09",
    "ciudad de mexico": "09",
    "distrito federal": "09",
    "dgo": "10",
    "durango": "10",
    "gto": "11",
    "guanajuato": "11",
    "gro": "12",
    "guerrero": "12",
    "hgo": "13",
    "hidalgo": "13",
    "jal": "14",
    "jalisco": "14",
    "edomex": "15",
    "edo mex": "15",
    "estado de mexico": "15",
    "mex": "15",
    "mich": "16",
    "michoacan": "16",
    "michoacan de ocampo": "16",
    "mor": "17",
    "morelos": "17",
    "nay": "18",
    "nayarit": "18",
    "nl": "19",
    "nuevo leon": "19",
    "oax": "20",
    "oaxaca": "20",
    "pue": "21",
    "puebla": "21",
    "qro": "22",
    "queretaro": "22",
    "qroo": "23",
    "q roo": "23",
    "quintana roo": "23",
    "slp": "24",
    "san luis potosi": "24",
    "sin": "25",
    "sinaloa": "25",
    "son": "26",
    "sonora": "26",
    "tab": "27",
    "tabasco": "27",
    "tamps": "28",
    "tamaulipas": "28",
    "tlax": "29",
    "tlaxcala": "29",
    "ver": "30",
    "veracruz": "30",
    "veracruz de ignacio de la llave": "30",
    "yuc": "31",
    "yucatan": "31",
    "zac": "32",
    "zacatecas": "32",
}


def normalize_text(text: str) -> str:
    s = (text or "").strip().lower()
    for src, dst in (
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ü", "u"),
        ("ñ", "n"),
    ):
        s = s.replace(src, dst)
    return re.sub(r"[^a-z0-9\s]", " ", s).strip()


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(float(str(val).replace(",", "")))
    except ValueError:
        return None


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val))
    except ValueError:
        return None


class GeoCatalog:
    """Accent-insensitive resolver for Mexican states, municipalities, and localities."""

    def __init__(self, engine: DuckDBEngine, http: InegiHttpClient) -> None:
        self.engine = engine
        self.http = http
        self._init_tables()

    def _init_tables(self) -> None:
        self.engine.execute_internal(
            """
            CREATE TABLE IF NOT EXISTS geo_states (
                cvegeo VARCHAR PRIMARY KEY,
                cve_ent VARCHAR,
                nomgeo VARCHAR,
                nom_abrev VARCHAR,
                pob_total BIGINT,
                pob_femenina BIGINT,
                pob_masculina BIGINT,
                total_viviendas_habitadas BIGINT
            );
            """
        )
        self.engine.execute_internal(
            """
            CREATE TABLE IF NOT EXISTS geo_municipalities (
                cvegeo VARCHAR PRIMARY KEY,
                cve_ent VARCHAR,
                cve_mun VARCHAR,
                nomgeo VARCHAR,
                cve_cab VARCHAR,
                pob_total BIGINT,
                pob_femenina BIGINT,
                pob_masculina BIGINT,
                total_viviendas_habitadas BIGINT
            );
            """
        )
        self.engine.execute_internal(
            """
            CREATE TABLE IF NOT EXISTS geo_localities (
                cvegeo VARCHAR PRIMARY KEY,
                cve_ent VARCHAR,
                cve_mun VARCHAR,
                cve_loc VARCHAR,
                nomgeo VARCHAR,
                ambito VARCHAR,
                latitud DOUBLE,
                longitud DOUBLE,
                altitud INTEGER,
                pob_total BIGINT,
                total_viviendas_habitadas BIGINT
            );
            """
        )

    async def ensure_states(self, force: bool = False) -> list[dict[str, Any]]:
        if not force:
            cached = self.engine.query_internal("SELECT * FROM geo_states ORDER BY cve_ent")
            if len(cached) >= 32:
                return cached

        payload = await self.http.get_json(f"{WSCATGEO_BASE}/mgee/")
        datos = payload.get("datos") or []
        for row in datos:
            self.engine.execute_internal(
                """
                INSERT OR REPLACE INTO geo_states
                (cvegeo, cve_ent, nomgeo, nom_abrev, pob_total, pob_femenina, pob_masculina, total_viviendas_habitadas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    str(row.get("cvegeo", "")).zfill(2),
                    str(row.get("cve_ent", "")).zfill(2),
                    row.get("nomgeo", ""),
                    row.get("nom_abrev", ""),
                    _to_int(row.get("pob_total")),
                    _to_int(row.get("pob_femenina")),
                    _to_int(row.get("pob_masculina")),
                    _to_int(row.get("total_viviendas_habitadas")),
                ],
            )
        return self.engine.query_internal("SELECT * FROM geo_states ORDER BY cve_ent")

    async def ensure_state_municipalities(self, cve_ent: str) -> list[dict[str, Any]]:
        ent = cve_ent.zfill(2)
        cached = self.engine.query_internal(
            "SELECT * FROM geo_municipalities WHERE cve_ent = ? ORDER BY cve_mun",
            [ent],
        )
        if cached:
            return cached

        payload = await self.http.get_json(f"{WSCATGEO_BASE}/mgem/{ent}")
        datos = payload.get("datos") or []
        self._cache_municipalities(datos)
        return self.engine.query_internal(
            "SELECT * FROM geo_municipalities WHERE cve_ent = ? ORDER BY cve_mun",
            [ent],
        )

    def _cache_municipalities(self, datos: list[dict[str, Any]]) -> None:
        for row in datos:
            cvegeo = str(row.get("cvegeo", "")).zfill(5)
            cve_ent = str(row.get("cve_ent", cvegeo[:2])).zfill(2)
            cve_mun = str(row.get("cve_mun", cvegeo[2:])).zfill(3)
            self.engine.execute_internal(
                """
                INSERT OR REPLACE INTO geo_municipalities
                (cvegeo, cve_ent, cve_mun, nomgeo, cve_cab, pob_total, pob_femenina, pob_masculina, total_viviendas_habitadas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    cvegeo,
                    cve_ent,
                    cve_mun,
                    row.get("nomgeo", ""),
                    str(row.get("cve_cab", "")).zfill(4) if row.get("cve_cab") else None,
                    _to_int(row.get("pob_total")),
                    _to_int(row.get("pob_femenina")),
                    _to_int(row.get("pob_masculina")),
                    _to_int(row.get("total_viviendas_habitadas")),
                ],
            )

    async def get_localities_for_municipality(self, cvegeo_mun: str) -> list[dict[str, Any]]:
        mun = cvegeo_mun.zfill(5)
        cached = self.engine.query_internal(
            "SELECT * FROM geo_localities WHERE cve_ent = ? AND cve_mun = ? ORDER BY pob_total DESC NULLS LAST",
            [mun[:2], mun[2:]],
        )
        if cached:
            return cached

        payload = await self.http.get_json(f"{WSCATGEO_BASE}/localidades/{mun}")
        datos = payload.get("datos") or []
        for row in datos:
            cvegeo = str(row.get("cvegeo", "")).zfill(9)
            self.engine.execute_internal(
                """
                INSERT OR REPLACE INTO geo_localities
                (cvegeo, cve_ent, cve_mun, cve_loc, nomgeo, ambito, latitud, longitud, altitud, pob_total, total_viviendas_habitadas)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    cvegeo,
                    str(row.get("cve_ent", cvegeo[:2])).zfill(2),
                    str(row.get("cve_mun", cvegeo[2:5])).zfill(3),
                    str(row.get("cve_loc", cvegeo[5:])).zfill(4),
                    row.get("nomgeo", ""),
                    row.get("ambito", ""),
                    _to_float(row.get("latitud")),
                    _to_float(row.get("longitud")),
                    _to_int(row.get("altitud")),
                    _to_int(row.get("pob_total")),
                    _to_int(row.get("total_viviendas_habitadas")),
                ],
            )
        return self.engine.query_internal(
            "SELECT * FROM geo_localities WHERE cve_ent = ? AND cve_mun = ? ORDER BY pob_total DESC NULLS LAST",
            [mun[:2], mun[2:]],
        )

    def _resolve_state_code(self, hint: str | None) -> str | None:
        if not hint:
            return None
        clean = re.sub(r"\s+", " ", normalize_text(hint))
        if clean.isdigit() and 1 <= int(clean) <= 32:
            return clean.zfill(2)
        if clean in STATE_ALIASES:
            return STATE_ALIASES[clean]
        # Partial state match in local geo_states table
        rows = self.engine.query_internal(
            """
            SELECT cve_ent
            FROM geo_states
            WHERE norm_txt(nomgeo) = ?
               OR norm_txt(nom_abrev) = ?
               OR norm_txt(nomgeo) LIKE ?
            ORDER BY length(nomgeo) ASC
            LIMIT 1
            """,
            [clean, clean, f"{clean}%"],
        )
        return rows[0]["cve_ent"] if rows else None

    def _extract_place_and_state(self, query: str, state_hint: str | None) -> tuple[str, str | None]:
        if state_hint:
            resolved_state = self._resolve_state_code(state_hint)
            return query.strip(), resolved_state

        if "," in query:
            parts = [p.strip() for p in query.split(",") if p.strip()]
            if len(parts) >= 2:
                st = self._resolve_state_code(parts[-1])
                if st:
                    return ", ".join(parts[:-1]), st

        # Check trailing state token (e.g., "Monterrey NL" or "Benito Juarez Quintana Roo")
        norm_q = re.sub(r"\s+", " ", normalize_text(query))
        words = norm_q.split()
        for tail_len in (3, 2, 1):
            if len(words) > tail_len:
                tail = " ".join(words[-tail_len:])
                st = STATE_ALIASES.get(tail)
                if st:
                    return " ".join(words[:-tail_len]), st

        return query.strip(), None

    async def resolve(
        self,
        query: str,
        *,
        level: Literal["auto", "state", "municipality", "locality"] = "auto",
        state_hint: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Resolve a Mexican geographic name or cvegeo code across state/municipality/locality."""
        await self.ensure_states()
        q = query.strip()

        # 1. Exact numeric cvegeo shortcut
        if q.isdigit():
            if len(q) <= 2:
                ent = q.zfill(2)
                rows = self.engine.query_internal(
                    "SELECT *, 'state' AS level FROM geo_states WHERE cve_ent = ?", [ent]
                )
                return {"query": query, "resolved_state": ent, "matches": rows}
            if len(q) <= 5:
                mun = q.zfill(5)
                await self.ensure_state_municipalities(mun[:2])
                rows = self.engine.query_internal(
                    """
                    SELECT m.*, s.nomgeo AS state_name, 'municipality' AS level
                    FROM geo_municipalities m
                    JOIN geo_states s ON s.cve_ent = m.cve_ent
                    WHERE m.cvegeo = ?
                    """,
                    [mun],
                )
                return {"query": query, "resolved_state": mun[:2], "matches": rows}
            if len(q) == 9:
                locs = await self.get_localities_for_municipality(q[:5])
                match = [loc for loc in locs if loc["cvegeo"] == q]
                return {"query": query, "resolved_state": q[:2], "matches": match}

        place_q, cve_ent = self._extract_place_and_state(q, state_hint)
        place_norm = re.sub(r"\s+", " ", normalize_text(place_q))

        matches: list[dict[str, Any]] = []

        # 2. Check state-level match if applicable
        if level in ("auto", "state"):
            st_code = self._resolve_state_code(place_q)
            if st_code and not cve_ent:
                st_rows = self.engine.query_internal(
                    "SELECT *, 'state' AS level FROM geo_states WHERE cve_ent = ?",
                    [st_code],
                )
                if level == "state" or place_norm in STATE_ALIASES:
                    return {
                        "query": query,
                        "resolved_state": st_code,
                        "matches": st_rows[:limit],
                    }
                matches.extend(st_rows)

        # 3. Municipality search (scoped by state if resolved, else via wscatgeo/v2/mgem/buscar)
        if level in ("auto", "municipality", "locality"):
            if cve_ent:
                await self.ensure_state_municipalities(cve_ent)
                muni_rows = self.engine.query_internal(
                    """
                    SELECT m.*, s.nomgeo AS state_name, 'municipality' AS level,
                           jaro_winkler_similarity(norm_txt(m.nomgeo), ?) AS sim
                    FROM geo_municipalities m
                    JOIN geo_states s ON s.cve_ent = m.cve_ent
                    WHERE m.cve_ent = ?
                      AND (
                        norm_txt(m.nomgeo) LIKE ?
                        OR jaro_winkler_similarity(norm_txt(m.nomgeo), ?) >= 0.72
                      )
                    ORDER BY
                        CASE WHEN norm_txt(m.nomgeo) = ? THEN 0
                             WHEN norm_txt(m.nomgeo) LIKE ? THEN 1
                             ELSE 2 END,
                        sim DESC,
                        m.pob_total DESC NULLS LAST
                    LIMIT ?
                    """,
                    [place_norm, cve_ent, f"%{place_norm}%", place_norm, place_norm, f"{place_norm}%", limit],
                )
            else:
                # Hit wscatgeo/v2/mgem/buscar/{token} to populate matching municipalities nationwide
                search_token = place_norm.split()[0] if place_norm else place_q
                if len(search_token) >= 2:
                    try:
                        resp = await self.http.get_json(
                            f"{WSCATGEO_BASE}/mgem/buscar/{quote(search_token)}"
                        )
                        self._cache_municipalities(resp.get("datos") or [])
                    except Exception:
                        pass
                muni_rows = self.engine.query_internal(
                    """
                    SELECT m.*, s.nomgeo AS state_name, 'municipality' AS level,
                           jaro_winkler_similarity(norm_txt(m.nomgeo), ?) AS sim
                    FROM geo_municipalities m
                    JOIN geo_states s ON s.cve_ent = m.cve_ent
                    WHERE norm_txt(m.nomgeo) LIKE ?
                       OR jaro_winkler_similarity(norm_txt(m.nomgeo), ?) >= 0.78
                    ORDER BY
                        CASE WHEN norm_txt(m.nomgeo) = ? THEN 0
                             WHEN norm_txt(m.nomgeo) LIKE ? THEN 1
                             ELSE 2 END,
                        sim DESC,
                        m.pob_total DESC NULLS LAST
                    LIMIT ?
                    """,
                    [place_norm, f"%{place_norm}%", place_norm, place_norm, f"{place_norm}%", limit],
                )

            if level == "locality" and muni_rows:
                top_mun = muni_rows[0]["cvegeo"]
                locs = await self.get_localities_for_municipality(top_mun)
                # Filter localities by query if distinct from municipality, else return largest localities
                filtered = [
                    {**loc, "level": "locality"}
                    for loc in locs
                    if place_norm in normalize_text(loc["nomgeo"])
                ]
                return {
                    "query": query,
                    "resolved_state": top_mun[:2],
                    "matches": (filtered or [{**loc, "level": "locality"} for loc in locs])[:limit],
                }

            matches.extend(muni_rows)

        # Attach cabecera coordinates for top municipality hit so callers get lat/lon immediately
        if matches and matches[0].get("level") == "municipality":
            top = matches[0]
            try:
                locs = await self.get_localities_for_municipality(top["cvegeo"])
                cab = next(
                    (loc for loc in locs if loc["cve_loc"] == top.get("cve_cab")),
                    locs[0] if locs else None,
                )
                if cab:
                    top["latitud"] = cab.get("latitud")
                    top["longitud"] = cab.get("longitud")
                    top["cabecera_nomgeo"] = cab.get("nomgeo")
            except Exception:
                pass

        return {
            "query": query,
            "resolved_state": cve_ent or (matches[0].get("cve_ent") if matches else None),
            "matches": matches[:limit],
        }
