"""Unit tests for catalogs, spatial/text macros, and read-only SQL guardrails."""

from __future__ import annotations

import pytest

from inegi_mcp.catalogs.indicators_catalog import IndicatorsCatalog
from inegi_mcp.catalogs.scian import ScianCatalog
from inegi_mcp.errors import InegiSqlSafetyError
from inegi_mcp.storage.duckdb_engine import DuckDBEngine, validate_readonly_sql


def test_norm_txt_and_haversine_macros(engine: DuckDBEngine) -> None:
    rows = engine.query_internal(
        """
        SELECT norm_txt('  San Pedro Garza García, N.L.  ') AS norm,
               round(haversine_m(19.4326, -99.1332, 19.4270, -99.1677), 0) AS dist_m
        """
    )
    assert rows[0]["norm"] == "san pedro garza garcia, n.l."
    # Zócalo CDMX to Ángel de la Independencia is ~3.67 km
    assert 3500 <= rows[0]["dist_m"] <= 3900


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "   -- just a comment",
        "DROP TABLE _ingested_datasets",
        "INSERT INTO _ingested_datasets (dataset_id) VALUES ('x')",
        "DELETE FROM _ingested_datasets",
        "COPY (SELECT 1) TO '/tmp/out.csv'",
        "ATTACH '/tmp/evil.db' AS evil",
        "INSTALL httpfs",
        "PRAGMA version",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT 1; DROP TABLE _ingested_datasets",
    ],
)
def test_readonly_sql_blocks_unsafe_statements(bad_sql: str) -> None:
    with pytest.raises(InegiSqlSafetyError):
        validate_readonly_sql(bad_sql)


@pytest.mark.asyncio
async def test_readonly_sql_allows_cte_and_truncates(engine: DuckDBEngine) -> None:
    res = await engine.execute_readonly_sql(
        "WITH nums AS (SELECT unnest(range(1, 12)) AS n) SELECT n FROM nums ORDER BY n;",
        max_rows=5,
    )
    assert res["columns"] == ["n"]
    assert res["row_count"] == 5
    assert res["truncated"] is True
    assert res["rows"][0]["n"] == 1


def test_scian_and_indicators_semantic_search(engine: DuckDBEngine) -> None:
    scian = ScianCatalog(engine)
    tacos = scian.search("taqueria", limit=5)
    assert tacos
    assert tacos[0]["code"] == "722514"

    cafes = scian.search("cafetería", limit=5)
    assert any(r["code"] == "722515" for r in cafes)

    ind = IndicatorsCatalog(engine)
    inf = ind.search("inflación inpc", limit=5)
    assert inf
    assert any(r["id"] in ("628194", "910392") for r in inf)
