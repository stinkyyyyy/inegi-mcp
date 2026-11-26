"""Semantic SCIAN economic activity code catalog."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from inegi_mcp.storage.duckdb_engine import DuckDBEngine

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


class ScianCatalog:
    """Accent-insensitive, synonym-aware SCIAN economic classification search."""

    def __init__(self, engine: DuckDBEngine) -> None:
        self.engine = engine
        self._load_seed()

    def _load_seed(self) -> None:
        self.engine.execute_internal(
            """
            CREATE TABLE IF NOT EXISTS scian_catalog (
                code VARCHAR PRIMARY KEY,
                level VARCHAR,
                sector_denue_code VARCHAR,
                title_es VARCHAR,
                keywords VARCHAR
            );
            """
        )
        seed_path = DATA_DIR / "scian_seed.json"
        records = json.loads(seed_path.read_text(encoding="utf-8"))
        for rec in records:
            self.engine.execute_internal(
                """
                INSERT OR REPLACE INTO scian_catalog
                (code, level, sector_denue_code, title_es, keywords)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    rec["code"],
                    rec["level"],
                    rec["sector_denue_code"],
                    rec["title_es"],
                    rec.get("keywords", ""),
                ],
            )

    def search(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return self.engine.query_internal(
                "SELECT * FROM scian_catalog WHERE level = 'sector' ORDER BY code LIMIT ?",
                [limit],
            )

        if re.fullmatch(r"\d{2,6}(?:-\d{2})?", q):
            return self.engine.query_internal(
                """
                SELECT *, 1.0 AS score
                FROM scian_catalog
                WHERE code LIKE ? OR sector_denue_code = ?
                ORDER BY length(code) ASC, code ASC
                LIMIT ?
                """,
                [f"{q}%", q, limit],
            )

        tokens = [t for t in re.split(r"\s+", q.lower()) if len(t) >= 2]
        rows = self.engine.query_internal(
            """
            SELECT *,
                   greatest(
                       jaro_winkler_similarity(norm_txt(title_es), norm_txt(?)),
                       jaro_winkler_similarity(norm_txt(keywords), norm_txt(?))
                   ) AS sim,
                   norm_txt(title_es || ' ' || keywords) AS searchable
            FROM scian_catalog
            """,
            [q, q],
        )

        scored: list[dict[str, Any]] = []
        for row in rows:
            searchable = row.pop("searchable", "")
            token_hits = sum(1 for t in tokens if self._norm(t) in searchable)
            sim = float(row.get("sim") or 0.0)
            score = token_hits * 1.5 + sim + (0.2 if row["level"] == "clase" else 0.0)
            if token_hits > 0 or sim >= 0.72:
                row["score"] = round(score, 3)
                scored.append(row)

        scored.sort(key=lambda r: (-r["score"], -len(r["code"]), r["code"]))
        return scored[:limit]

    @staticmethod
    def _norm(s: str) -> str:
        for src, dst in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ü", "u"), ("ñ", "n")):
            s = s.replace(src, dst)
        return s
