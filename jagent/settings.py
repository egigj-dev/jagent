# Reads settings from the environment, falling back to the project .env. ENV_PATH is that file;
# api_settings(prefix) returns the <prefix>_BASE_URL, _API_KEY and _MODEL values an API client needs.
import os
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def env_value(name):
    # The environment wins over .env; None when neither sets the name.
    if name in os.environ:
        return os.environ[name]
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == name:
                return value.strip().strip("\"'")
    return None


def api_settings(prefix):
    settings = {}
    for name in (f"{prefix}_BASE_URL", f"{prefix}_API_KEY", f"{prefix}_MODEL"):
        value = env_value(name)
        if not value:
            raise ValueError(f"Set {name} in .env or the environment")
        settings[name] = value
    if not settings[f"{prefix}_BASE_URL"].endswith("/v1"):
        raise ValueError(f"{prefix}_BASE_URL must end in /v1")
    return settings
