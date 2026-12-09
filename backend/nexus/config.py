"""Validate the local runtime configuration without logging its input values."""

import os
import re
from typing import Annotated, Self

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

# Reject example patterns (including repeated characters or repeating blocks).
PASSWORD_PATTERN = re.compile(r"[0-9a-f]{64}")
REPEATED_BLOCK = re.compile(r"(.+?)\1+")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NEXUS_", hide_input_in_errors=True)

    postgres_host: str = Field(default="db", min_length=1)
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_password: SecretStr
    redis_host: str = Field(default="redis", min_length=1)
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_password: SecretStr
    probe_timeout: Annotated[float, Field(ge=0.1, le=5, allow_inf_nan=False)] = 1.0

    @model_validator(mode="after")
    def validate_credentials(self) -> Self:
        validate_passwords(
            self.postgres_password.get_secret_value(),
            self.redis_password.get_secret_value(),
        )
        return self

    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username="nexus",
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database="nexus",
        )


def validate_passwords(*passwords: str) -> None:
    for password in passwords:
        if not PASSWORD_PATTERN.fullmatch(password) or REPEATED_BLOCK.fullmatch(
            password
        ):
            raise ValueError("generate credentials with scripts/init_env.py")
    if len(set(passwords)) != len(passwords):
        raise ValueError("service credentials must be distinct")


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError:
        raise SystemExit(
            "Invalid NEXUS configuration. Check runtime settings and generated credentials."
        ) from None


if __name__ == "__main__":
    settings = load_settings()
    try:
        validate_passwords(
            settings.postgres_password.get_secret_value(),
            settings.redis_password.get_secret_value(),
            os.environ.get("NEXUS_POSTGRES_ADMIN_PASSWORD", ""),
        )
    except ValueError:
        raise SystemExit(
            "Invalid NEXUS credentials. Run scripts/init_env.py."
        ) from None
