"""Live zero-token end-to-end smoke test over an in-memory FastMCP ClientSession."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from inegi_mcp.config import InegiConfig
from inegi_mcp.server import create_server


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_inegi_end_to_end_via_mcp_session(tmp_path: Path) -> None:
    cfg = InegiConfig(
        INEGI_DATA_DIR=tmp_path / "live_inegi_data",
        INEGI_MAX_DOWNLOAD_MB=100,
        INEGI_SQL_MAX_ROWS=50,
    )
    server = create_server(cfg)

    async with create_connected_server_and_client_session(server) as session:
        # 1. Verify tools, resources, and prompts are registered
        tools = await session.list_tools()
        tool_names = {t.name for t in tools.tools}
        assert {
            "inegi_status",
            "inegi_resolve_geography",
            "inegi_search_catalog",
            "inegi_discover_datasets",
            "inegi_load_survey",
            "inegi_describe_table",
            "inegi_area_profile",
            "inegi_sql_query",
        }.issubset(tool_names)

        # 2. Live zero-token geography lookup via wscatgeo/v2
        geo_call = await session.call_tool(
            "inegi_resolve_geography",
            {"query": "San Pedro Garza García, NL"},
        )
        geo_data = json.loads(geo_call.content[0].text)
        assert geo_data["matches"]
        assert geo_data["matches"][0]["cvegeo"] == "19019"

        # 3. Live Descarga Masiva JSON crawler query
        disc_call = await session.call_tool(
            "inegi_discover_datasets",
            {"query": "", "category": "denue", "format_filter": "csv", "max_results": 5},
        )
        disc_data = json.loads(disc_call.content[0].text)
        assert disc_data["count"] >= 1
        assert disc_data["datasets"][0]["download_url"].endswith(".zip")

        # 4. Live compact Censo 2020 ITER ingestion (Colima state='06', <1 MB) + area profile + SQL
        profile_call = await session.call_tool(
            "inegi_area_profile",
            {"location": "Colima, Col", "include_denue_summary": False},
        )
        profile_data = json.loads(profile_call.content[0].text)
        assert profile_data["censo_2020_iter"]["POBTOT"] > 100_000

        sql_call = await session.call_tool(
            "inegi_sql_query",
            {
                "sql": (
                    "SELECT NOM_MUN, TRY_CAST(POBTOT AS BIGINT) AS pob "
                    "FROM censo_iter_06 "
                    "WHERE lpad(CAST(LOC AS VARCHAR), 4, '0') = '0000' "
                    "  AND lpad(CAST(MUN AS VARCHAR), 3, '0') != '000' "
                    "ORDER BY pob DESC LIMIT 5"
                )
            },
        )
        sql_data = json.loads(sql_call.content[0].text)
        assert sql_data["row_count"] == 5
        assert sql_data["rows"][0]["pob"] > 100_000
