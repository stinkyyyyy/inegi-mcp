"""Local DuckDB analytical engine with read-only SQL guardrails and spatial/text macros."""

from __future__ import annotations

import asyncio
import datetime
import decimal
import json
import re
import threading
from pathlib import Path
from typing import Any

import duckdb

from inegi_mcp.errors import InegiSqlSafetyError

ALLOWED_START_KEYWORDS = {"SELECT", "WITH", "DESCRIBE", "SHOW", "SUMMARIZE", "EXPLAIN"}

FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|"
    r"ATTACH|DETACH|COPY|EXPORT|IMPORT|INSTALL|LOAD|PRAGMA|SET|CALL|"
    r"READ_CSV|READ_CSV_AUTO|READ_PARQUET|READ_JSON|READ_JSON_AUTO|"
    r"READ_TEXT|READ_BLOB|PARQUET_SCAN|CSV_SCAN|SQLITE_SCAN|GLOB"
    r")\b",
    re.IGNORECASE,
)


def _strip_sql_comments_and_strings(sql: str) -> tuple[str, str]:
    """Return (comment_stripped_sql, strings_and_comments_stripped_sql)."""
    # Remove /* ... */ block comments and -- line comments
    no_comments = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_comments = re.sub(r"--[^\n]*", " ", no_comments)
    # Replace single-quoted strings with '' to safely inspect keywords/semicolons
    no_strings = re.sub(r"'(?:''|[^'])*'", "''", no_comments)
    return no_comments.strip(), no_strings.strip()


def validate_readonly_sql(sql: str) -> str:
    """Validate that SQL is a single, safe, read-only statement."""
    if not sql or not sql.strip():
        raise InegiSqlSafetyError("SQL query cannot be empty.")

    cleaned, stripped = _strip_sql_comments_and_strings(sql)
    cleaned = cleaned.rstrip(";").strip()
    stripped = stripped.rstrip(";").strip()

    if not stripped:
        raise InegiSqlSafetyError("SQL query contains no executable tokens.")

    if ";" in stripped:
        raise InegiSqlSafetyError("Multi-statement SQL queries are not allowed.")

    first_token = stripped.split(None, 1)[0].upper()
    if first_token not in ALLOWED_START_KEYWORDS:
        raise InegiSqlSafetyError(
            f"Only read-only queries ({', '.join(sorted(ALLOWED_START_KEYWORDS))}) are allowed; "
            f"got '{first_token}'."
        )

    match = FORBIDDEN_SQL_PATTERN.search(stripped)
    if match:
        raise InegiSqlSafetyError(
            f"Forbidden SQL keyword or file-access function '{match.group(1)}' is blocked in read-only mode."
        )

    return cleaned


def _json_safe(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def sanitize_identifier(name: str) -> str:
    """Normalize a raw name into a safe lowercase DuckDB identifier."""
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = "table_data"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:64]


class DuckDBEngine:
    """Thread-safe DuckDB wrapper managing metadata, macros, and read-only SQL queries."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = duckdb.connect(str(self.db_path))
        self._bootstrap()

    def _bootstrap(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS _ingested_datasets (
                    dataset_id VARCHAR PRIMARY KEY,
                    source_url VARCHAR,
                    program VARCHAR,
                    period VARCHAR,
                    table_names_json VARCHAR,
                    row_count BIGINT,
                    size_bytes BIGINT,
                    notes VARCHAR,
                    ingested_at TIMESTAMP DEFAULT current_timestamp
                );
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS _data_dictionaries (
                    table_name VARCHAR,
                    column_name VARCHAR,
                    description VARCHAR,
                    metadata_json VARCHAR,
                    PRIMARY KEY (table_name, column_name)
                );
                """
            )
            self._conn.execute(
                """
                CREATE OR REPLACE MACRO norm_txt(s) AS
                    regexp_replace(
                        translate(
                            lower(trim(coalesce(CAST(s AS VARCHAR), ''))),
                            'áéíóúüñàèìòùâêîôû',
                            'aeiouunaeiouaeiou'
                        ),
                        '\\s+', ' ', 'g'
                    );
                """
            )
            self._conn.execute(
                """
                CREATE OR REPLACE MACRO haversine_m(lat1, lon1, lat2, lon2) AS
                    2.0 * 6371000.0 * asin(sqrt(
                        least(
                            1.0,
                            pow(sin(radians(lat2 - lat1) / 2.0), 2) +
                            cos(radians(lat1)) * cos(radians(lat2)) *
                            pow(sin(radians(lon2 - lon1) / 2.0), 2)
                        )
                    ));
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def execute_internal(self, sql: str, params: list[Any] | tuple[Any, ...] | None = None) -> None:
        with self._lock:
            if params is not None:
                self._conn.execute(sql, params)
            else:
                self._conn.execute(sql)

    def query_internal(
        self, sql: str, params: list[Any] | tuple[Any, ...] | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, params) if params is not None else self._conn.execute(sql)
            cols = [desc[0] for desc in cur.description or []]
            rows = cur.fetchall()
            return [
                {col: _json_safe(val) for col, val in zip(cols, row, strict=True)}
                for row in rows
            ]

    def table_exists(self, table_name: str) -> bool:
        rows = self.query_internal(
            """
            SELECT count(*) AS cnt
            FROM information_schema.tables
            WHERE table_schema = 'main' AND table_name = ?
            """,
            [table_name],
        )
        return bool(rows and rows[0]["cnt"] > 0)

    def list_tables(self, include_internal: bool = False) -> list[dict[str, Any]]:
        rows = self.query_internal(
            """
            SELECT table_name, table_type
            FROM information_schema.tables
            WHERE table_schema = 'main'
            ORDER BY table_name
            """
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            tname = row["table_name"]
            if not include_internal and tname.startswith("_"):
                continue
            cnt_row = self.query_internal(f'SELECT count(*) AS cnt FROM "{tname}"')
            out.append(
                {
                    "table_name": tname,
                    "table_type": row["table_type"],
                    "row_count": cnt_row[0]["cnt"] if cnt_row else 0,
                }
            )
        return out

    def describe_table(
        self,
        table_name: str,
        *,
        column_search: str | None = None,
        sample_rows: int = 5,
    ) -> dict[str, Any]:
        if not self.table_exists(table_name):
            raise InegiSqlSafetyError(f"Table or view '{table_name}' does not exist in DuckDB.")

        cols = self.query_internal(f'DESCRIBE "{table_name}"')
        dicts = self.query_internal(
            """
            SELECT column_name, description, metadata_json
            FROM _data_dictionaries
            WHERE table_name = ?
            """,
            [table_name],
        )
        dict_map = {d["column_name"].lower(): d for d in dicts}

        enriched_cols = []
        search_norm = column_search.strip().lower() if column_search else None
        for col in cols:
            cname = col["column_name"]
            d_entry = dict_map.get(cname.lower())
            desc = d_entry["description"] if d_entry else None
            if search_norm:
                haystack = f"{cname} {desc or ''}".lower()
                if search_norm not in haystack:
                    continue
            enriched_cols.append(
                {
                    "column_name": cname,
                    "column_type": col["column_type"],
                    "description": desc,
                }
            )

        cnt_row = self.query_internal(f'SELECT count(*) AS cnt FROM "{table_name}"')
        samples = (
            self.query_internal(f'SELECT * FROM "{table_name}" LIMIT {max(0, min(sample_rows, 20))}')
            if sample_rows > 0
            else []
        )
        return {
            "table_name": table_name,
            "row_count": cnt_row[0]["cnt"] if cnt_row else 0,
            "total_columns": len(cols),
            "columns": enriched_cols,
            "sample_rows": samples,
        }

    def get_ingested_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        rows = self.query_internal(
            "SELECT * FROM _ingested_datasets WHERE dataset_id = ?",
            [dataset_id],
        )
        if not rows:
            return None
        row = dict(rows[0])
        row["tables"] = json.loads(row.pop("table_names_json") or "[]")
        return row

    def list_ingested_datasets(self) -> list[dict[str, Any]]:
        rows = self.query_internal(
            "SELECT * FROM _ingested_datasets ORDER BY ingested_at DESC"
        )
        for row in rows:
            row["tables"] = json.loads(row.pop("table_names_json") or "[]")
        return rows

    def record_ingested_dataset(
        self,
        *,
        dataset_id: str,
        source_url: str,
        program: str,
        period: str,
        tables: list[dict[str, Any]],
        row_count: int,
        size_bytes: int,
        notes: str = "",
    ) -> None:
        self.execute_internal(
            """
            INSERT OR REPLACE INTO _ingested_datasets
                (dataset_id, source_url, program, period, table_names_json, row_count, size_bytes, notes, ingested_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)
            """,
            [
                dataset_id,
                source_url,
                program,
                period,
                json.dumps(tables, ensure_ascii=False),
                row_count,
                size_bytes,
                notes,
            ],
        )

    def upsert_dictionary_entries(
        self, table_name: str, entries: list[tuple[str, str, dict[str, Any] | None]]
    ) -> int:
        if not entries:
            return 0
        with self._lock:
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO _data_dictionaries
                    (table_name, column_name, description, metadata_json)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        table_name,
                        col,
                        desc,
                        json.dumps(meta or {}, ensure_ascii=False),
                    )
                    for col, desc, meta in entries
                ],
            )
        return len(entries)

    async def execute_readonly_sql(self, sql: str, max_rows: int = 200) -> dict[str, Any]:
        cleaned_sql = validate_readonly_sql(sql)
        capped_rows = max(1, min(max_rows, 1000))

        def _run() -> dict[str, Any]:
            with self._lock:
                cur = self._conn.execute(cleaned_sql)
                cols = [d[0] for d in cur.description or []]
                fetched = cur.fetchmany(capped_rows + 1)
                truncated = len(fetched) > capped_rows
                rows = fetched[:capped_rows]
                records = [
                    {c: _json_safe(v) for c, v in zip(cols, r, strict=True)}
                    for r in rows
                ]
                return {
                    "columns": cols,
                    "row_count": len(records),
                    "truncated": truncated,
                    "max_rows_applied": capped_rows,
                    "rows": records,
                }

        try:
            return await asyncio.to_thread(_run)
        except duckdb.Error as exc:
            raise InegiSqlSafetyError(f"DuckDB SQL error: {exc}") from exc
