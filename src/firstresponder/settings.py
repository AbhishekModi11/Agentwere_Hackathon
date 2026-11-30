"""Project settings for the First Responder skeleton (R11.2)."""

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

_LIMITS_FILE = Path(__file__).resolve().parents[2] / "config" / "limits.yaml"


class Settings(BaseSettings):
    """Load local configuration with environment overrides (R11.2)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        yaml_file=_LIMITS_FILE,
        yaml_file_encoding="utf-8",
    )

    llm_provider: Literal["groq", "gemini"] | None = None
    llm_model: str | None = None
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None

    alert_webhook_token: SecretStr | None = None
    control_token: SecretStr | None = None
    kill_flag_path: Path = Path("out/KILL")
    sandbox_base_url: str = "http://127.0.0.1:8000"
    sandbox_services: frozenset[str] = frozenset({"demo-service"})

    auto_approve_rollback: bool = True
    recovery_window_seconds: float = Field(default=15, gt=0, allow_inf_nan=False)
    recovery_poll_seconds: float = Field(default=3, gt=0, allow_inf_nan=False)

    max_llm_tokens: int = Field(default=16_000, gt=0)
    max_cost_usd: float = Field(gt=0, allow_inf_nan=False)
    max_steps: int = Field(gt=0)
    max_wall_time_seconds: int = Field(gt=0)
    tool_timeout_seconds: float = Field(gt=0, allow_inf_nan=False)
    alert_error_rate_threshold: float = Field(gt=0, le=1)

    @field_validator("sandbox_base_url")
    @classmethod
    def validate_sandbox_origin(cls, value: str) -> str:
        """Accept the published loopback port or the Compose service (R4.4)."""
        parsed = urlsplit(value)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "demo-service"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or not parsed.port
        ):
            raise ValueError("Expected a local sandbox HTTP origin with a port")
        return f"http://{parsed.hostname}:{parsed.port}"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Use YAML as the lowest-priority settings source (R11.2)."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            file_secret_settings,
            YamlConfigSettingsSource(settings_cls),
        )
