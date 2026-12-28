"""Programmatic Alembic upgrade (the entrypoint and the tests)."""

from pathlib import Path

from alembic import command
from alembic.config import Config

from .config import get_settings

_SERVER_DIR = Path(__file__).resolve().parent.parent.parent


def _alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(_SERVER_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_SERVER_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url or get_settings().sqlalchemy_url)
    return cfg


def upgrade_to_head(url: str | None = None) -> None:
    get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    command.upgrade(_alembic_config(url), "head")
