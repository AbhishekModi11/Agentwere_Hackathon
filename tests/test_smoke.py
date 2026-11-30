from pathlib import Path

from pytest import MonkeyPatch

from firstresponder.settings import Settings


def test_settings_load_yaml_and_environment(monkeypatch: MonkeyPatch) -> None:
    """The project YAML loads and the process environment takes precedence (R11.2)."""
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    monkeypatch.delenv("MAX_STEPS", raising=False)

    defaults = Settings(_env_file=None)
    assert defaults.max_steps == 20

    monkeypatch.setenv("MAX_STEPS", "8")
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    configured = Settings(_env_file=None)
    assert configured.max_steps == 8
    assert configured.llm_provider == "groq"
