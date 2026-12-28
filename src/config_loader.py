"""Configuration and environment secrets loader with Pydantic validation."""

from __future__ import annotations

import os
import re
from datetime import time
from pathlib import Path
from typing import Any, Literal, Mapping, Optional
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator


class ConfigError(ValueError):
    """Raised when configuration or required runtime secrets are invalid or missing."""


def _validate_http_url(value: str, field_name: str = "url") -> str:
    cleaned = value.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{field_name} must be a valid http:// or https:// URL")
    return cleaned


class FeedSource(BaseModel):
    """Single RSS/Atom feed definition."""

    name: str = Field(min_length=1)
    url: str
    category: Literal["ai_tech", "world_politics"]
    lang: Literal["en", "zh"] = "en"
    weight: float = Field(default=1.0, ge=0.1, le=5.0)
    enabled: bool = True
    timeout_seconds: Optional[float] = Field(default=None, ge=1.0, le=60.0)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("source name must not be blank")
        return cleaned

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        return _validate_http_url(v, "source url")


class ScheduleConfig(BaseModel):
    """Scheduling, lookback window, and polling configuration."""

    timezone: str = "Asia/Shanghai"
    target_push_time: str = "09:00:00"
    lookback_hours: int = Field(default=36, ge=12, le=72)
    max_wait_minutes: int = Field(default=35, ge=0, le=120)
    page_poll_timeout_seconds: int = Field(default=300, ge=0, le=900)
    page_poll_interval_seconds: int = Field(default=10, ge=1, le=60)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("timezone must not be blank")
        try:
            ZoneInfo(cleaned)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise ValueError(f"invalid timezone: {v}") from exc
        return cleaned

    @field_validator("target_push_time")
    @classmethod
    def _validate_target_push_time(cls, v: str) -> str:
        cleaned = v.strip()
        if not re.fullmatch(r"\d{2}:\d{2}:\d{2}", cleaned):
            raise ValueError("target_push_time must be in HH:MM:SS format")
        try:
            time.fromisoformat(cleaned)
        except ValueError as exc:
            raise ValueError(f"invalid target_push_time: {v}") from exc
        return cleaned


class FilterConfig(BaseModel):
    """Content volume bounds, keyword filtering, and deduplication thresholds."""

    ai_tech_min: int = Field(default=7, ge=1)
    ai_tech_max: int = Field(default=9, ge=1)
    world_politics_min: int = Field(default=6, ge=1)
    world_politics_max: int = Field(default=9, ge=1)
    total_min: int = Field(default=12, ge=1)
    total_max: int = Field(default=18, ge=1)
    blocked_keywords: list[str] = Field(default_factory=list)
    focus_keywords: list[str] = Field(default_factory=list)
    dedup_days: int = Field(default=7, ge=1, le=30)
    title_similarity_threshold: float = Field(default=0.78, ge=0.4, le=1.0)
    max_items_per_source: int = Field(default=15, ge=1, le=50)

    @model_validator(mode="after")
    def _validate_bounds(self) -> FilterConfig:
        if self.ai_tech_min > self.ai_tech_max:
            raise ValueError("ai_tech_min must be <= ai_tech_max")
        if self.world_politics_min > self.world_politics_max:
            raise ValueError("world_politics_min must be <= world_politics_max")
        if self.total_min > self.total_max:
            raise ValueError("total_min must be <= total_max")
        if self.ai_tech_min + self.world_politics_min > self.total_max:
            raise ValueError("ai_tech_min + world_politics_min must be <= total_max")
        if self.ai_tech_max + self.world_politics_max < self.total_min:
            raise ValueError("ai_tech_max + world_politics_max must be >= total_min")
        return self


class AIConfig(BaseModel):
    """AI curator driver settings."""

    provider: Literal["gemini", "openai_compatible"] = "gemini"
    gemini_model: str = "gemini-helium"
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"
    timeout_seconds: float = Field(default=90.0, ge=5.0, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=5)
    temperature: float = Field(default=0.2, ge=0.0, le=1.0)

    @field_validator("gemini_model")
    @classmethod
    def _validate_gemini_model(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("gemini_model must not be empty")
        if cleaned.lower().startswith(("gemini-1.", "gemini-2.")):
            raise ValueError(f"legacy Gemini model prefix is not allowed: {cleaned}")
        return cleaned


class WeChatConfig(BaseModel):
    """WeChat Official Test Account API settings."""

    api_base: str = "https://api.weixin.qq.com"
    max_field_chars: int = Field(default=18, ge=1, le=20)
    request_timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)


class AppConfig(BaseModel):
    """Root application configuration loaded from config.yaml."""

    site_title: str = "每日早报"
    pages_base_url: Optional[str] = None
    history_file: str = "data/seen_history.json"
    reports_dir: str = "reports"
    sources: list[FeedSource] = Field(min_length=1)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    filters: FilterConfig = Field(default_factory=FilterConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    wechat: WeChatConfig = Field(default_factory=WeChatConfig)


def _clean_opt_str(value: str | None) -> Optional[str]:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


class SecretsConfig(BaseModel):
    """Runtime credentials and environment overrides."""

    gemini_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    openai_base_url: Optional[str] = None
    openai_model: Optional[str] = None
    wechat_app_id: Optional[str] = None
    wechat_app_secret: Optional[str] = None
    wechat_openid: Optional[str] = None
    wechat_template_id: Optional[str] = None
    wechat_alert_template_id: Optional[str] = None
    pages_base_url: Optional[str] = None

    @model_validator(mode="after")
    def _default_alert_template(self) -> SecretsConfig:
        if not self.wechat_alert_template_id and self.wechat_template_id:
            self.wechat_alert_template_id = self.wechat_template_id
        return self


def load_dotenv_if_present(dotenv_path: Path | str = ".env") -> dict[str, str]:
    """Load key=value pairs from a .env file without overriding existing os.environ keys."""
    path = Path(dotenv_path)
    if not path.is_file():
        return {}

    parsed: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        parsed[key] = val
        if key not in os.environ:
            os.environ[key] = val

    return parsed


def load_config(
    config_path: str | Path = "config.yaml",
    env: Mapping[str, str] | None = None,
) -> tuple[AppConfig, SecretsConfig]:
    """Load and validate config.yaml and runtime environment secrets."""
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")

    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_data: Any = yaml.safe_load(raw_text)
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"Failed to read YAML config {path}: {exc}") from exc

    if not isinstance(raw_data, dict):
        raise ConfigError(f"Configuration root in {path} must be a YAML mapping")

    try:
        app_config = AppConfig.model_validate(raw_data)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration in {path}: {exc}") from exc

    if env is None:
        dotenv_vars = load_dotenv_if_present(path.parent / ".env")
        effective_env: Mapping[str, str] = {**dotenv_vars, **os.environ}
    else:
        effective_env = env

    secrets = SecretsConfig(
        gemini_api_key=_clean_opt_str(effective_env.get("GEMINI_API_KEY")),
        openai_api_key=_clean_opt_str(effective_env.get("OPENAI_API_KEY")),
        openai_base_url=_clean_opt_str(effective_env.get("OPENAI_BASE_URL")),
        openai_model=_clean_opt_str(effective_env.get("OPENAI_MODEL")),
        wechat_app_id=_clean_opt_str(effective_env.get("WECHAT_APP_ID")),
        wechat_app_secret=_clean_opt_str(effective_env.get("WECHAT_APP_SECRET")),
        wechat_openid=_clean_opt_str(effective_env.get("WECHAT_OPENID")),
        wechat_template_id=_clean_opt_str(effective_env.get("WECHAT_TEMPLATE_ID")),
        wechat_alert_template_id=_clean_opt_str(effective_env.get("WECHAT_ALERT_TEMPLATE_ID")),
        pages_base_url=_clean_opt_str(effective_env.get("PAGES_BASE_URL")),
    )

    return app_config, secrets


def derive_pages_base_url(
    config: AppConfig,
    secrets: SecretsConfig,
    env: Mapping[str, str] | None = None,
    allow_local_fallback: bool = False,
) -> str:
    """Derive the GitHub Pages base URL from secrets, config, or GITHUB_REPOSITORY."""
    if secrets.pages_base_url:
        cleaned = secrets.pages_base_url.strip().rstrip("/")
        if cleaned:
            return cleaned

    if config.pages_base_url:
        cleaned = config.pages_base_url.strip().rstrip("/")
        if cleaned:
            return cleaned

    effective_env = env if env is not None else os.environ
    gh_repo = _clean_opt_str(effective_env.get("GITHUB_REPOSITORY"))
    if gh_repo and "/" in gh_repo:
        owner, repo = (part.strip() for part in gh_repo.split("/", 1))
        if owner and repo:
            if repo.lower() == f"{owner.lower()}.github.io":
                return f"https://{owner}.github.io"
            return f"https://{owner}.github.io/{repo}"

    if allow_local_fallback:
        return ""

    raise ConfigError(
        "Unable to determine GitHub Pages base URL; set PAGES_BASE_URL, "
        "config.pages_base_url, or GITHUB_REPOSITORY"
    )


def build_report_url(base_url: str, date_str: str) -> str:
    """Build the full or relative URL for a daily report page."""
    cleaned_base = base_url.strip().rstrip("/")
    if cleaned_base:
        return f"{cleaned_base}/reports/{date_str}.html"
    return f"reports/{date_str}.html"


def validate_runtime_secrets(
    secrets: SecretsConfig,
    *,
    require_ai: bool,
    require_wechat: bool,
    ai_provider: str = "gemini",
) -> None:
    """Ensure required credentials for the current execution mode are present."""
    missing: list[str] = []

    if require_ai:
        if ai_provider == "gemini":
            if not secrets.gemini_api_key:
                missing.append("GEMINI_API_KEY")
        elif ai_provider == "openai_compatible":
            if not secrets.openai_api_key:
                missing.append("OPENAI_API_KEY")
        else:
            raise ConfigError(f"Unsupported AI provider: {ai_provider}")

    if require_wechat:
        if not secrets.wechat_app_id:
            missing.append("WECHAT_APP_ID")
        if not secrets.wechat_app_secret:
            missing.append("WECHAT_APP_SECRET")
        if not secrets.wechat_openid:
            missing.append("WECHAT_OPENID")
        if not secrets.wechat_template_id:
            missing.append("WECHAT_TEMPLATE_ID")

    if missing:
        raise ConfigError(f"Missing required runtime secrets: {', '.join(missing)}")
