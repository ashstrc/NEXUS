import secrets

import pytest
from nexus.config import Settings


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("NEXUS_POSTGRES_PASSWORD", secrets.token_hex(32))
    monkeypatch.setenv("NEXUS_REDIS_PASSWORD", secrets.token_hex(32))
    monkeypatch.setenv("NEXUS_PROBE_TIMEOUT", "0.1")
    return Settings()
