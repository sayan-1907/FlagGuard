"""
Pytest configuration and shared fixtures for FlagGuard backend tests.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

# Ensure backend/ is on sys.path
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# Set deterministic test environment variables BEFORE importing config/database/main
os.environ.setdefault("LLM_PROVIDER", "gemini")
os.environ.setdefault("LLM_MODEL", "gemini-2.5-flash")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("GITHUB_TOKEN", "github_pat_test_token")
os.environ.setdefault("GITHUB_ALLOWED_REPOS", "acme/shop")
os.environ.setdefault("FLAGSMITH_API_KEY", "ser.test-flagsmith-org-key")
os.environ.setdefault("FLAGSMITH_API_URL", "https://api.flagsmith.com/api/v1")
os.environ.setdefault("FLAGSMITH_PROJECT_ID", "101")
os.environ.setdefault("FLAGSMITH_ENVIRONMENTS", "Development:dev_env_key_123,Production:prod_env_key_456")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")


@pytest_asyncio.fixture
async def db_and_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Provide a fresh SQLite DB (temp file) and httpx.AsyncClient against FastAPI app.
    """
    import httpx
    import database
    from config import get_settings
    import main

    db_file = tmp_path / "test_flagguard.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.delenv("FLAGGUARD_ADMIN_TOKEN", raising=False)

    get_settings.cache_clear()
    await database.close_db()
    await database.init_db()

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client, database.get_session_factory(), get_settings()

    await database.close_db()
    get_settings.cache_clear()

