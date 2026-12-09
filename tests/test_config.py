import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from nexus.config import Settings, load_settings
from pydantic import ValidationError


def test_valid_settings_and_redacted_repr(settings: Settings) -> None:
    postgres = settings.postgres_password.get_secret_value()
    redis = settings.redis_password.get_secret_value()
    assert settings.probe_timeout == 0.1
    assert settings.database_url().get_backend_name() == "postgresql"
    assert postgres not in repr(settings)
    assert postgres not in str(settings.database_url())
    assert redis not in settings.model_dump_json()


@pytest.mark.parametrize("name", ["NEXUS_REDIS_PASSWORD", "NEXUS_POSTGRES_PASSWORD"])
def test_missing_password(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, name: str
) -> None:
    monkeypatch.delenv(name)
    with pytest.raises(SystemExit, match="Invalid NEXUS configuration"):
        load_settings()


@pytest.mark.parametrize("password", ["", "changeme", "0" * 64, "0123456789abcdef" * 4])
def test_rejects_default_or_malformed_credentials(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, password: str
) -> None:
    monkeypatch.setenv("NEXUS_REDIS_PASSWORD", password)
    with pytest.raises(ValidationError) as error:
        Settings()
    if password:
        assert password not in str(error.value)


def test_rejects_shared_credentials(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    password = settings.postgres_password.get_secret_value()
    monkeypatch.setenv("NEXUS_REDIS_PASSWORD", password)
    with pytest.raises(ValidationError, match="distinct") as error:
        Settings()
    assert password not in str(error.value)


@pytest.mark.parametrize(
    "name,value",
    [
        ("NEXUS_POSTGRES_PORT", "0"),
        ("NEXUS_REDIS_PORT", "65536"),
        ("NEXUS_PROBE_TIMEOUT", "10"),
        ("NEXUS_PROBE_TIMEOUT", "nan"),
    ],
)
def test_rejects_invalid_network_settings(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_env_generator_creates_private_file_and_preserves_it(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    command = [sys.executable, "scripts/init_env.py", str(path)]
    first = subprocess.run(command, check=True, capture_output=True)
    original = path.read_bytes()
    assert not first.stdout
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    generated = dict(line.split("=", 1) for line in path.read_text().splitlines())
    assert len(set(generated.values())) == 3
    assert all(len(value) == 64 for value in generated.values())
    second = subprocess.run(command, check=False, capture_output=True)
    assert second.returncode == 1
    assert not second.stdout
    assert path.read_bytes() == original


def test_preflight_rejects_reused_admin_password(settings: Settings) -> None:
    password = settings.postgres_password.get_secret_value()
    result = subprocess.run(
        [sys.executable, "-m", "nexus.config"],
        env={
            **os.environ,
            "PYTHONPATH": "backend",
            "NEXUS_POSTGRES_ADMIN_PASSWORD": password,
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Invalid NEXUS credentials" in result.stderr
    assert password not in result.stderr
