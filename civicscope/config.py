"""Settings, all from environment variables with safe local defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass
class Settings:
    db_path: Path = field(default_factory=lambda: Path(
        os.environ.get("CIVICSCOPE_DB", Path.cwd() / "data" / "civicscope.db")))
    region: str = field(default_factory=lambda: os.environ.get("CIVICSCOPE_REGION", "los_angeles"))
    # Needed to edit when the app is served beyond this computer. Without it, editing is
    # possible only from the computer running the app.
    editor_key: str = field(default_factory=lambda: os.environ.get("CIVICSCOPE_EDITOR_KEY", ""))
    allowed_hosts: list[str] = field(default_factory=lambda: [
        h.strip() for h in os.environ.get("CIVICSCOPE_ALLOWED_HOSTS", "").split(",") if h.strip()])
    socrata_token: str = field(default_factory=lambda: os.environ.get("SOCRATA_APP_TOKEN", ""))
    contact: str = field(default_factory=lambda: os.environ.get("CIVICSCOPE_CONTACT", ""))
    tile_url: str = field(default_factory=lambda: os.environ.get(
        "CIVICSCOPE_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"))
    tile_attribution: str = field(default_factory=lambda: os.environ.get(
        "CIVICSCOPE_TILE_ATTRIBUTION",
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'))
    refresh_hours: float = 0
    stale_days: int = 14

    @property
    def local_only(self) -> bool:
        return not self.allowed_hosts and not self.editor_key
