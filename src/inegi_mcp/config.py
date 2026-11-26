"""Configuration settings for inegi-mcp."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class InegiConfig(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
    )

    inegi_token: str | None = Field(default=None, alias="INEGI_TOKEN")
    inegi_indicadores_token: str | None = Field(default=None, alias="INEGI_INDICADORES_TOKEN")
    inegi_denue_token: str | None = Field(default=None, alias="INEGI_DENUE_TOKEN")
    inegi_sakbe_token: str | None = Field(default=None, alias="INEGI_SAKBE_TOKEN")

    inegi_data_dir: Path = Field(
        default_factory=lambda: Path.home() / ".local" / "share" / "inegi-mcp",
        alias="INEGI_DATA_DIR",
    )
    inegi_max_download_mb: int = Field(default=500, ge=1, alias="INEGI_MAX_DOWNLOAD_MB")
    inegi_sql_max_rows: int = Field(default=200, ge=1, le=1000, alias="INEGI_SQL_MAX_ROWS")

    @property
    def effective_indicadores_token(self) -> str | None:
        return (self.inegi_indicadores_token or self.inegi_token or "").strip() or None

    @property
    def effective_denue_token(self) -> str | None:
        return (self.inegi_denue_token or self.inegi_token or "").strip() or None

    @property
    def effective_sakbe_token(self) -> str | None:
        return (self.inegi_sakbe_token or "").strip() or None

    @property
    def db_path(self) -> Path:
        return self.inegi_data_dir / "inegi.duckdb"

    @property
    def downloads_dir(self) -> Path:
        return self.inegi_data_dir / "downloads"

    @property
    def staging_dir(self) -> Path:
        return self.inegi_data_dir / "staging"

    def ensure_dirs(self) -> None:
        self.inegi_data_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
