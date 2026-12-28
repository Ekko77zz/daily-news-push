"""Unit tests for src/config_loader.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config_loader import (
    AIConfig,
    AppConfig,
    ConfigError,
    FeedSource,
    FilterConfig,
    ScheduleConfig,
    SecretsConfig,
    build_report_url,
    derive_pages_base_url,
    load_config,
    load_dotenv_if_present,
    validate_runtime_secrets,
)


def _write_minimal_yaml(tmp_path: Path, extra: str = "") -> Path:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        """
site_title: "测试早报"
sources:
  - name: "OpenAI News"
    url: "https://openai.com/news/rss.xml"
    category: "ai_tech"
    lang: "en"
"""
        + extra,
        encoding="utf-8",
    )
    return cfg


def test_load_config_valid_yaml_and_env_overrides(tmp_path: Path) -> None:
    cfg_path = _write_minimal_yaml(tmp_path)
    env = {
        "GEMINI_API_KEY": "  gem-key-123  ",
        "OPENAI_API_KEY": "   ",
        "WECHAT_APP_ID": "wx123",
        "WECHAT_APP_SECRET": "sec456",
        "WECHAT_OPENID": "openid789",
        "WECHAT_TEMPLATE_ID": "tmpl001",
    }

    app_cfg, secrets = load_config(cfg_path, env=env)

    assert app_cfg.site_title == "测试早报"
    assert len(app_cfg.sources) == 1
    assert app_cfg.ai.provider == "gemini"
    assert app_cfg.ai.gemini_model == "gemini-helium"
    assert secrets.gemini_api_key == "gem-key-123"
    assert secrets.openai_api_key is None
    assert secrets.wechat_template_id == "tmpl001"
    assert secrets.wechat_alert_template_id == "tmpl001"


def test_load_config_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.yaml", env={})


def test_load_config_invalid_yaml_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("- not a mapping\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML mapping"):
        load_config(bad, env={})


def test_load_dotenv_if_present_does_not_override_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nGEMINI_API_KEY="from_dotenv"\nexport WECHAT_APP_ID=\'wx_dotenv\'\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GEMINI_API_KEY", "from_os_environ")
    monkeypatch.delenv("WECHAT_APP_ID", raising=False)

    parsed = load_dotenv_if_present(env_file)

    assert parsed["GEMINI_API_KEY"] == "from_dotenv"
    assert parsed["WECHAT_APP_ID"] == "wx_dotenv"
    import os

    assert os.environ["GEMINI_API_KEY"] == "from_os_environ"
    assert os.environ["WECHAT_APP_ID"] == "wx_dotenv"


def test_derive_pages_base_url_precedence_and_repo_types() -> None:
    base_cfg = AppConfig(
        pages_base_url="https://custom.example.com/news/",
        sources=[
            FeedSource(
                name="Test",
                url="https://example.com/rss.xml",
                category="ai_tech",
            )
        ],
    )
    # 1. Secrets overrides config and GITHUB_REPOSITORY
    secrets_override = SecretsConfig(pages_base_url="https://secret.example.com/")
    assert (
        derive_pages_base_url(
            base_cfg,
            secrets_override,
            env={"GITHUB_REPOSITORY": "alice/daily-news-push"},
        )
        == "https://secret.example.com"
    )

    # 2. Config overrides GITHUB_REPOSITORY
    assert (
        derive_pages_base_url(
            base_cfg,
            SecretsConfig(),
            env={"GITHUB_REPOSITORY": "alice/daily-news-push"},
        )
        == "https://custom.example.com/news"
    )

    # 3. Project Pages repo
    no_url_cfg = AppConfig(
        sources=[
            FeedSource(
                name="Test",
                url="https://example.com/rss.xml",
                category="ai_tech",
            )
        ]
    )
    assert (
        derive_pages_base_url(
            no_url_cfg,
            SecretsConfig(),
            env={"GITHUB_REPOSITORY": "alice/daily-news-push"},
        )
        == "https://alice.github.io/daily-news-push"
    )

    # 4. User root Pages repo
    assert (
        derive_pages_base_url(
            no_url_cfg,
            SecretsConfig(),
            env={"GITHUB_REPOSITORY": "Alice/alice.github.io"},
        )
        == "https://Alice.github.io"
    )

    # 5. Local fallback vs strict error
    assert (
        derive_pages_base_url(
            no_url_cfg, SecretsConfig(), env={}, allow_local_fallback=True
        )
        == ""
    )
    with pytest.raises(ConfigError):
        derive_pages_base_url(no_url_cfg, SecretsConfig(), env={})


def test_build_report_url() -> None:
    assert (
        build_report_url("https://alice.github.io/daily-news-push/", "2026-12-28")
        == "https://alice.github.io/daily-news-push/reports/2026-12-28.html"
    )
    assert build_report_url("", "2026-12-28") == "reports/2026-12-28.html"


@pytest.mark.parametrize("bad_model", ["", "   ", "gemini-1.0-pro", "gemini-2.1-flash"])
def test_ai_config_rejects_empty_and_legacy_gemini_models(bad_model: str) -> None:
    with pytest.raises(ValueError):
        AIConfig(gemini_model=bad_model)


def test_ai_config_accepts_gemini_helium() -> None:
    cfg = AIConfig(gemini_model="gemini-helium")
    assert cfg.gemini_model == "gemini-helium"


def test_filter_config_cross_field_validation() -> None:
    # Valid default
    assert FilterConfig().total_max == 18

    with pytest.raises(ValueError):
        FilterConfig(ai_tech_min=10, ai_tech_max=8)

    with pytest.raises(ValueError):
        FilterConfig(world_politics_min=10, world_politics_max=8)

    with pytest.raises(ValueError):
        FilterConfig(total_min=15, total_max=12)

    with pytest.raises(ValueError):
        FilterConfig(ai_tech_min=8, world_politics_min=8, total_max=15)

    with pytest.raises(ValueError):
        FilterConfig(ai_tech_max=5, world_politics_max=5, total_min=12)


def test_schedule_config_validators() -> None:
    cfg = ScheduleConfig(timezone="Asia/Shanghai", target_push_time="09:00:00")
    assert cfg.timezone == "Asia/Shanghai"

    with pytest.raises(ValueError):
        ScheduleConfig(timezone="Mars/Olympus_Mons")

    with pytest.raises(ValueError):
        ScheduleConfig(target_push_time="9:00")


def test_validate_runtime_secrets_reports_exact_missing_keys() -> None:
    with pytest.raises(ConfigError) as exc_info:
        validate_runtime_secrets(
            SecretsConfig(),
            require_ai=True,
            require_wechat=True,
            ai_provider="gemini",
        )
    msg = str(exc_info.value)
    for key in (
        "GEMINI_API_KEY",
        "WECHAT_APP_ID",
        "WECHAT_APP_SECRET",
        "WECHAT_OPENID",
        "WECHAT_TEMPLATE_ID",
    ):
        assert key in msg

    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        validate_runtime_secrets(
            SecretsConfig(),
            require_ai=True,
            require_wechat=False,
            ai_provider="openai_compatible",
        )

    validate_runtime_secrets(
        SecretsConfig(
            gemini_api_key="k",
            wechat_app_id="id",
            wechat_app_secret="sec",
            wechat_openid="oid",
            wechat_template_id="tid",
        ),
        require_ai=True,
        require_wechat=True,
        ai_provider="gemini",
    )
