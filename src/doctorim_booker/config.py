"""Local configuration with process environment overrides."""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values


class ConfigError(ValueError):
    """A configuration error safe to display to the operator."""


@dataclass(frozen=True)
class Settings:
    model: str
    check_interval: int
    mode: Literal["dry_run", "auto"]
    once: bool
    browser_profile: Path
    openai_enabled: bool
    telegram_enabled: bool
    openai_api_key: str | None = field(repr=False)
    telegram_bot_token: str | None = field(repr=False)


@dataclass(frozen=True)
class LoginCredentials:
    patient_id: str = field(repr=False)
    phone: str = field(repr=False)


def _read_env(env_file: Path) -> dict[str, str | None]:
    try:
        return dotenv_values(env_file, interpolate=False)
    except (OSError, UnicodeError):
        raise ConfigError("Could not read .env. Check its permissions and UTF-8 encoding.") from None


def _value(values: dict[str, str | None], name: str, default: str = "") -> str:
    return (os.environ.get(name, values.get(name, default)) or "").strip()


def load_login_credentials(env_file: Path = Path(".env")) -> LoginCredentials | None:
    values = _read_env(env_file)
    patient_id = _value(values, "DOCTORIM_PATIENT_ID")
    phone = _value(values, "DOCTORIM_PATIENT_PHONE") or _value(values, "DOCTORIM_PATIENT_PHONE_NUMBER")
    if not patient_id and not phone:
        return None
    if not patient_id or not phone:
        raise ConfigError(
            "Set DOCTORIM_PATIENT_ID and either DOCTORIM_PATIENT_PHONE or "
            "DOCTORIM_PATIENT_PHONE_NUMBER, or leave login credentials blank."
        )
    return LoginCredentials(patient_id, phone)


def load_settings(env_file: Path = Path(".env")) -> Settings:
    values = _read_env(env_file)

    def value(name: str, default: str = "") -> str:
        return _value(values, name, default)

    def flag(name: str) -> bool:
        setting = value(name, "false").lower()
        if setting not in {"true", "false"}:
            raise ConfigError(f"Set {name} to true or false.")
        return setting == "true"

    def required(name: str) -> str:
        setting = value(name)
        if not setting:
            raise ConfigError(f"Set {name} in .env or the environment.")
        return setting

    mode = value("DOCTORIM_MODE", "dry_run")
    if mode != "dry_run" and mode != "auto":
        raise ConfigError("Set DOCTORIM_MODE to dry_run or auto.")

    try:
        interval = int(value("DOCTORIM_CHECK_INTERVAL", "60"))
    except ValueError:
        raise ConfigError("Set DOCTORIM_CHECK_INTERVAL to a positive integer.") from None
    if interval <= 0:
        raise ConfigError("Set DOCTORIM_CHECK_INTERVAL to a positive integer.")

    model = value("DOCTORIM_MODEL", "gpt-6.2-sol")
    if not model:
        raise ConfigError("Set DOCTORIM_MODEL to a model name.")

    openai_enabled = flag("DOCTORIM_OPENAI_ENABLED")
    telegram_enabled = flag("DOCTORIM_TELEGRAM_ENABLED")
    profile_path = value("DOCTORIM_BROWSER_PROFILE", ".browser-profile")
    if not profile_path:
        raise ConfigError("Set DOCTORIM_BROWSER_PROFILE to a local Chromium profile directory.")

    return Settings(
        model=model,
        check_interval=interval,
        mode=mode,
        once=flag("DOCTORIM_ONCE"),
        browser_profile=Path(profile_path).expanduser(),
        openai_enabled=openai_enabled,
        telegram_enabled=telegram_enabled,
        openai_api_key=required("OPENAI_API_KEY") if openai_enabled else None,
        telegram_bot_token=required("TELEGRAM_BOT_TOKEN") if telegram_enabled else None,
    )
