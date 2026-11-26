"""Semantic Banco de Indicadores (BIE / BISE) catalog."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from inegi_mcp.storage.duckdb_engine import DuckDBEngine

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class IndicatorsCatalog:
    """Searchable catalog of verified BIE & BISE indicator IDs."""

    def __init__(self, engine: DuckDBEngine) -> None:
        self.engine = engine
        self._load_seed()

    def _load_seed(self) -> None:
        self.engine.execute_internal(
            """
            CREATE TABLE IF NOT EXISTS indicators_catalog (
                id VARCHAR PRIMARY KEY,
                name VARCHAR,
                source VARCHAR,
                geo_coverage VARCHAR,
                unit VARCHAR,
                frequency VARCHAR,
                topic VARCHAR,
                keywords VARCHAR
            );
            """
        )
        seed_path = DATA_DIR / "indicators_seed.json"
        records = json.loads(seed_path.read_text(encoding="utf-8"))
        for rec in records:
            self.engine.execute_internal(
                """
                INSERT OR REPLACE INTO indicators_catalog
                (id, name, source, geo_coverage, unit, frequency, topic, keywords)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    str(rec["id"]),
                    rec["name"],
                    rec["source"],
                    rec["geo_coverage"],
                    rec["unit"],
                    rec["frequency"],
                    rec["topic"],
                    rec.get("keywords", ""),
                ],
            )

    def get_by_id(self, indicator_id: str) -> dict[str, Any] | None:
        rows = self.engine.query_internal(
            "SELECT * FROM indicators_catalog WHERE id = ?", [str(indicator_id).strip()]
        )
        return rows[0] if rows else None

    def search(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return self.engine.query_internal(
                "SELECT * FROM indicators_catalog ORDER BY topic, id LIMIT ?", [limit]
            )

        if q.isdigit():
            exact = self.get_by_id(q)
            if exact:
                return [{**exact, "score": 10.0}]

        tokens = [t for t in re.split(r"\s+", q.lower()) if len(t) >= 2]
        rows = self.engine.query_internal(
            """
            SELECT *,
                   greatest(
                       jaro_winkler_similarity(norm_txt(name), norm_txt(?)),
                       jaro_winkler_similarity(norm_txt(keywords), norm_txt(?))
                   ) AS sim,
                   norm_txt(name || ' ' || topic || ' ' || keywords) AS searchable
            FROM indicators_catalog
            """,
            [q, q],
        )

        scored: list[dict[str, Any]] = []
        for row in rows:
            searchable = row.pop("searchable", "")
            token_hits = sum(1 for t in tokens if self._norm(t) in searchable)
            sim = float(row.get("sim") or 0.0)
            score = token_hits * 1.5 + sim
            if token_hits > 0 or sim >= 0.72:
                row["score"] = round(score, 3)
                scored.append(row)

        scored.sort(key=lambda r: (-r["score"], r["id"]))
        return scored[:limit]

    @staticmethod
    def _norm(s: str) -> str:
        for src, dst in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u"), ("ñ", "n")):
            s = s.replace(src, dst)
        return s
