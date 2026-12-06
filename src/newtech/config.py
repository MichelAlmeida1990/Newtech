import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Simple settings container – no pydantic dependency.
# ---------------------------------------------------------------------------
class Settings:
    """Namespace holding the configuration read from environment variables."""

    # Root of the project (two directories up from this file)
    ROOT: Path = Path(__file__).resolve().parents[2]

    # Database resolution – mirrors the original logic from the old app.py
    _local_appdata = os.environ.get("LOCALAPPDATA", "")
    if _local_appdata:
        LEGACY_DB = Path(_local_appdata) / "NewTech" / "newtech.sqlite3"
        PRIVATE_DB = Path(_local_appdata) / "NewTech" / "newtech.sqlite3"
    else:
        LEGACY_DB = Path.home() / ".local/share/NewTech/newtech.sqlite3"
        PRIVATE_DB = Path.home() / ".local/share/NewTech/newtech.sqlite3"

    # Which DB to use: respect NEWTECH_DATABASE env, otherwise fall back to private if it exists, else legacy
    _db_env = os.environ.get("NEWTECH_DATABASE")
    if _db_env:
        DB = Path(_db_env)
    elif PRIVATE_DB.exists():
        DB = PRIVATE_DB
    elif LEGACY_DB.exists():
        DB = LEGACY_DB
    else:
        DB = Path("newtech.sqlite3")  # fallback – will be created on first run

    ASSETS: Path = ROOT / "assets"
    BRAND_IMAGE: str = "/assets/newtech-identidade.jpeg"
    MIN_PASSWORD_LENGTH: int = 8
    DEFAULT_PORT: int = 8765

    # -----------------------------------------------------------------
    # Convenience property that returns a singleton instance (so other modules
    # can simply do `from newtech.config import settings` and get the same object)
    # -----------------------------------------------------------------
    _instance = None

    @classmethod
    def _get_instance(cls):
        if cls._instance is None:
            cls._instance = Settings()
        return cls._instance

    @classmethod
    def load(cls):
        """Force creation of the instance (call once at app startup)."""
        cls._get_instance()


# Create the singleton the first time it is imported.
# Other modules should import `settings` from this package.
settings = Settings._get_instance()