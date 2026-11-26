"""Shared pytest fixtures for inegi-mcp."""

from __future__ import annotations

from pathlib import Path

import pytest

from inegi_mcp.config import InegiConfig
from inegi_mcp.http_client import InegiHttpClient
from inegi_mcp.storage.duckdb_engine import DuckDBEngine
from inegi_mcp.storage.ingestor import ArchiveIngestor


@pytest.fixture
def tmp_config(tmp_path: Path) -> InegiConfig:
    cfg = InegiConfig(
        INEGI_DATA_DIR=tmp_path / "inegi_data",
        INEGI_MAX_DOWNLOAD_MB=50,
        INEGI_SQL_MAX_ROWS=100,
    )
    cfg.ensure_dirs()
    return cfg


@pytest.fixture
def engine(tmp_config: InegiConfig) -> DuckDBEngine:
    db = DuckDBEngine(tmp_config.db_path)
    yield db
    db.close()


@pytest.fixture
async def http_client() -> InegiHttpClient:
    client = InegiHttpClient()
    yield client
    await client.aclose()


@pytest.fixture
def ingestor(tmp_config: InegiConfig, engine: DuckDBEngine, http_client: InegiHttpClient) -> ArchiveIngestor:
    return ArchiveIngestor(
        engine=engine,
        http=http_client,
        downloads_dir=tmp_config.downloads_dir,
        staging_dir=tmp_config.staging_dir,
        max_download_mb=tmp_config.inegi_max_download_mb,
    )
