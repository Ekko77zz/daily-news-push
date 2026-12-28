"""Unit tests for src/main.py CLI modes, timing, URL polling, and failure alerts."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml

from src import main as main_mod
from src.curator import CuratedItem, CuratedReport, WeChatCardFields
from src.dedup import HistoryEntry
from src.fetcher import FetchError, FetchSummary, RawArticle, SourceFetchResult


def _write_test_config(tmp_path: Path, history_path: Path, reports_dir: Path) -> Path:
    cfg = {
        "site_title": "每日早报测试",
        "pages_base_url": None,
        "history_file": str(history_path),
        "reports_dir": str(reports_dir),
        "schedule": {
            "timezone": "Asia/Shanghai",
            "target_push_time": "09:00:00",
            "lookback_hours": 36,
            "max_wait_minutes": 35,
            "page_poll_timeout_seconds": 30,
            "page_poll_interval_seconds": 5,
        },
        "filters": {
            "ai_tech_min": 1,
            "ai_tech_max": 3,
            "world_politics_min": 1,
            "world_politics_max": 3,
            "total_min": 2,
            "total_max": 6,
            "dedup_days": 7,
            "title_similarity_threshold": 0.78,
            "max_items_per_source": 10,
            "blocked_keywords": ["优惠券"],
            "focus_keywords": ["AI"],
        },
        "ai": {
            "provider": "gemini",
            "gemini_model": "gemini-helium",
            "timeout_seconds": 30.0,
            "max_retries": 1,
            "temperature": 0.2,
        },
        "wechat": {
            "api_base": "https://api.weixin.qq.com",
            "max_field_chars": 18,
            "request_timeout_seconds": 10.0,
        },
        "sources": [
            {
                "name": "OpenAI News",
                "url": "https://openai.com/news/rss.xml",
                "category": "ai_tech",
                "lang": "en",
                "weight": 1.5,
                "enabled": True,
            },
            {
                "name": "BBC World",
                "url": "https://feeds.bbci.co.uk/news/world/rss.xml",
                "category": "world_politics",
                "lang": "en",
                "weight": 1.4,
                "enabled": True,
            },
        ],
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return cfg_path


def _sample_fetch_summary() -> FetchSummary:
    now = datetime(2026, 12, 28, 0, 30, tzinfo=timezone.utc)
    articles = [
        RawArticle(
            title="OpenAI releases new reasoning model",
            url="https://openai.com/news/model-x",
            source_name="OpenAI News",
            category="ai_tech",
            lang="en",
            published_at=now,
            summary_text="OpenAI announced a new reasoning model.",
            weight=1.5,
        ),
        RawArticle(
            title="Central bank holds interest rates steady",
            url="https://www.bbc.com/news/world-123",
            source_name="BBC World",
            category="world_politics",
            lang="en",
            published_at=now,
            summary_text="Policymakers kept rates unchanged.",
            weight=1.4,
        ),
    ]
    return FetchSummary(
        articles=articles,
        source_results=[
            SourceFetchResult(
                source_name="OpenAI News",
                url="https://openai.com/news/rss.xml",
                category="ai_tech",
                status="ok",
                fetched_count=1,
                kept_count=1,
            ),
            SourceFetchResult(
                source_name="BBC World",
                url="https://feeds.bbci.co.uk/news/world/rss.xml",
                category="world_politics",
                status="ok",
                fetched_count=1,
                kept_count=1,
            ),
        ],
        total_sources=2,
        ok_sources=2,
        empty_sources=0,
        failed_sources=0,
    )


def _sample_report(date_str: str = "2026-12-28") -> CuratedReport:
    return CuratedReport(
        date_str=date_str,
        highlights=["OpenAI 发布新推理模型。", "央行维持基准利率不变。"],
        ai_tech=[
            CuratedItem(
                title="OpenAI 发布新一代推理模型",
                summary="OpenAI 宣布推出新一代推理模型，重点提升复杂任务准确率与工具调用稳定性。",
                category="ai_tech",
                sources=["OpenAI News"],
                url="https://openai.com/news/model-x",
            )
        ],
        world_politics=[
            CuratedItem(
                title="主要央行宣布维持基准利率不变",
                summary="货币政策委员会决定暂停调整基准利率，后续将根据通胀与就业数据动态评估。",
                category="world_politics",
                sources=["BBC World"],
                url="https://www.bbc.com/news/world-123",
            )
        ],
        card=WeChatCardFields(
            date="12月28日 周一",
            tech_top="OpenAI发布新推理模型",
            world_top="主要央行维持利率不变",
            summary="共2条精选·约3分钟读完",
        ),
        reading_minutes=3,
        generated_at="2026-12-28T08:42:00+08:00",
    )


def _clear_all_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "WECHAT_APP_ID",
        "WECHAT_APP_SECRET",
        "WECHAT_OPENID",
        "WECHAT_TEMPLATE_ID",
        "WECHAT_ALERT_TEMPLATE_ID",
        "PAGES_BASE_URL",
        "GITHUB_REPOSITORY",
        "GITHUB_RUN_ID",
    ):
        monkeypatch.delenv(var, raising=False)


def test_compute_wait_seconds_cases(caplog: pytest.LogCaptureFixture) -> None:
    tz = ZoneInfo("Asia/Shanghai")

    # Already past target time -> 0.0
    now_after = datetime(2026, 12, 28, 9, 0, 5, tzinfo=tz)
    assert main_mod.compute_wait_seconds(now_after, "09:00:00", 35) == 0.0

    # Exactly at target -> 0.0
    now_exact = datetime(2026, 12, 28, 9, 0, 0, tzinfo=tz)
    assert main_mod.compute_wait_seconds(now_exact, "09:00:00", 35) == 0.0

    # Within max_wait_minutes -> exact delta
    now_before = datetime(2026, 12, 28, 8, 45, 30, tzinfo=tz)
    assert main_mod.compute_wait_seconds(now_before, "09:00:00", 35) == 870.0

    # Exceeds max_wait_minutes -> logs warning and returns 0.0
    now_far = datetime(2026, 12, 28, 7, 0, 0, tzinfo=tz)
    with caplog.at_level(logging.WARNING):
        wait_s = main_mod.compute_wait_seconds(now_far, "09:00:00", 35)
    assert wait_s == 0.0
    assert "exceeding max_wait_minutes=35" in caplog.text


@pytest.mark.asyncio
async def test_wait_until_target_time_sleeps_only_when_positive() -> None:
    from src.config_loader import ScheduleConfig

    tz = ZoneInfo("Asia/Shanghai")
    schedule = ScheduleConfig(timezone="Asia/Shanghai", target_push_time="09:00:00", max_wait_minutes=35)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    waited = await main_mod.wait_until_target_time(
        schedule,
        sleep_fn=fake_sleep,
        now_fn=lambda: datetime(2026, 12, 28, 8, 55, 0, tzinfo=tz),
    )
    assert waited == 300.0
    assert sleeps == [300.0]

    sleeps.clear()
    waited_zero = await main_mod.wait_until_target_time(
        schedule,
        sleep_fn=fake_sleep,
        now_fn=lambda: datetime(2026, 12, 28, 9, 5, 0, tzinfo=tz),
    )
    assert waited_zero == 0.0
    assert sleeps == []


@pytest.mark.asyncio
async def test_poll_url_until_ready_retries_and_succeeds() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("DNS/connection warming", request=request)
        if attempts == 2:
            return httpx.Response(404, text="Not deployed yet")
        return httpx.Response(200, text="<html>ok</html>")

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ready = await main_mod.poll_url_until_ready(
            "https://user.github.io/daily-news-push/reports/2026-12-28.html",
            timeout_seconds=30,
            interval_seconds=5,
            client=client,
            sleep_fn=fake_sleep,
        )

    assert ready is True
    assert attempts == 3
    assert sleeps == [5.0, 5.0]


@pytest.mark.asyncio
async def test_poll_url_until_ready_timeout_returns_false(caplog: pytest.LogCaptureFixture) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(404, text="Still missing")

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING):
            ready = await main_mod.poll_url_until_ready(
                "https://user.github.io/daily-news-push/reports/2026-12-28.html",
                timeout_seconds=12,
                interval_seconds=5,
                client=client,
                sleep_fn=fake_sleep,
            )

    assert ready is False
    assert attempts >= 3
    assert "Timed out" in caplog.text


def test_dry_run_renders_html_without_wechat_wait_or_history_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_all_secrets(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    history_path = tmp_path / "seen_history.json"
    initial_history = json.dumps({"version": 1, "updated_at": None, "items": []})
    history_path.write_text(initial_history, encoding="utf-8")
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    async def fake_fetch(*args: Any, **kwargs: Any) -> FetchSummary:
        return _sample_fetch_summary()

    async def fake_curate(articles: Any, date_str: str, app_cfg: Any, secrets: Any) -> CuratedReport:
        assert len(articles) == 2
        return _sample_report(date_str)

    async def forbid_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Should not be called in --dry-run mode")

    async def fake_enrich(report: CuratedReport, *args: Any, **kwargs: Any) -> CuratedReport:
        return report

    monkeypatch.setattr(main_mod, "fetch_all_sources", fake_fetch)
    monkeypatch.setattr(main_mod, "curate_articles", fake_curate)
    monkeypatch.setattr(main_mod, "enrich_report_with_full_text", fake_enrich)
    monkeypatch.setattr(main_mod, "send_daily_report", forbid_call)
    monkeypatch.setattr(main_mod, "send_alert", forbid_call)
    monkeypatch.setattr(main_mod, "poll_url_until_ready", forbid_call)
    monkeypatch.setattr(main_mod, "wait_until_target_time", forbid_call)

    rc = main_mod.main(["--dry-run", "--date", "2026-12-28", "--config", str(cfg_path)])

    assert rc == 0
    assert (reports_dir / "2026-12-28.html").is_file()
    assert (reports_dir / "index.html").is_file()
    assert not (reports_dir / "2026-12-28.meta.json").exists()
    assert not (reports_dir / "latest.meta.json").exists()
    assert history_path.read_text(encoding="utf-8") == initial_history


def test_build_only_and_notify_only_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_all_secrets(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/daily-news-push")

    history_path = tmp_path / "seen_history.json"
    history_path.write_text('{"version": 1, "updated_at": null, "items": []}', encoding="utf-8")
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    async def fake_fetch(*args: Any, **kwargs: Any) -> FetchSummary:
        return _sample_fetch_summary()

    async def fake_curate(articles: Any, date_str: str, app_cfg: Any, secrets: Any) -> CuratedReport:
        return _sample_report(date_str)

    async def forbid_notify(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("--build-only must not poll, wait, or send WeChat")

    async def fake_enrich(report: CuratedReport, *args: Any, **kwargs: Any) -> CuratedReport:
        return report

    monkeypatch.setattr(main_mod, "fetch_all_sources", fake_fetch)
    monkeypatch.setattr(main_mod, "curate_articles", fake_curate)
    monkeypatch.setattr(main_mod, "enrich_report_with_full_text", fake_enrich)
    monkeypatch.setattr(main_mod, "send_daily_report", forbid_notify)
    monkeypatch.setattr(main_mod, "poll_url_until_ready", forbid_notify)
    monkeypatch.setattr(main_mod, "wait_until_target_time", forbid_notify)

    rc_build = main_mod.main(["--build-only", "--date", "2026-12-28", "--config", str(cfg_path)])
    assert rc_build == 0

    assert (reports_dir / "2026-12-28.html").is_file()
    dated_meta = json.loads((reports_dir / "2026-12-28.meta.json").read_text(encoding="utf-8"))
    latest_meta = json.loads((reports_dir / "latest.meta.json").read_text(encoding="utf-8"))
    assert dated_meta == latest_meta
    assert dated_meta["date_str"] == "2026-12-28"
    assert dated_meta["report_url"] == "https://alice.github.io/daily-news-push/reports/2026-12-28.html"
    assert dated_meta["card"]["tech_top"] == "OpenAI发布新推理模型"

    history_data = json.loads(history_path.read_text(encoding="utf-8"))
    assert len(history_data["items"]) == 2

    # Now switch to --notify-only (no --date -> reads latest.meta.json)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("WECHAT_APP_ID", "wx-app")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret")
    monkeypatch.setenv("WECHAT_OPENID", "wx-openid")
    monkeypatch.setenv("WECHAT_TEMPLATE_ID", "wx-tpl")

    calls: list[tuple[str, Any]] = []

    async def fake_poll(url: str, **kwargs: Any) -> bool:
        calls.append(("poll", url))
        return False  # Even on timeout, notify-only should proceed to push

    async def fake_wait(schedule: Any, **kwargs: Any) -> float:
        calls.append(("wait", schedule.target_push_time))
        return 0.0

    async def fake_send(report: CuratedReport, report_url: str, secrets: Any, wechat_cfg: Any) -> dict[str, Any]:
        calls.append(("send", (report.date_str, report_url, report.card.tech_top)))
        return {"errcode": 0, "errmsg": "ok", "msgid": 99}

    monkeypatch.setattr(main_mod, "poll_url_until_ready", fake_poll)
    monkeypatch.setattr(main_mod, "wait_until_target_time", fake_wait)
    monkeypatch.setattr(main_mod, "send_daily_report", fake_send)

    rc_notify = main_mod.main(["--notify-only", "--config", str(cfg_path)])
    assert rc_notify == 0
    assert calls == [
        ("poll", "https://alice.github.io/daily-news-push/reports/2026-12-28.html"),
        ("wait", "09:00:00"),
        (
            "send",
            (
                "2026-12-28",
                "https://alice.github.io/daily-news-push/reports/2026-12-28.html",
                "OpenAI发布新推理模型",
            ),
        ),
    ]

    # Explicit --date with --no-wait --skip-page-check skips poll & wait
    calls.clear()
    rc_notify_fast = main_mod.main(
        [
            "--notify-only",
            "--date",
            "2026-12-28",
            "--no-wait",
            "--skip-page-check",
            "--config",
            str(cfg_path),
        ]
    )
    assert rc_notify_fast == 0
    assert [c[0] for c in calls] == ["send"]


def test_empty_after_dedup_raises_and_triggers_alert_in_live_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_all_secrets(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("WECHAT_APP_ID", "wx-app")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret")
    monkeypatch.setenv("WECHAT_OPENID", "wx-openid")
    monkeypatch.setenv("WECHAT_TEMPLATE_ID", "wx-tpl")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/daily-news-push")
    monkeypatch.setenv("GITHUB_RUN_ID", "98765")

    history_path = tmp_path / "seen_history.json"
    now = datetime(2026, 12, 28, 0, 0, tzinfo=timezone.utc)
    # Pre-seed history with both URLs from _sample_fetch_summary so dedup leaves 0 kept
    from src.dedup import save_history

    save_history(
        history_path,
        [
            HistoryEntry(
                url="https://openai.com/news/model-x",
                title="OpenAI releases new reasoning model",
                norm_title="openai releases new reasoning model",
                seen_at=now,
                category="ai_tech",
            ),
            HistoryEntry(
                url="https://bbc.com/news/world-123",
                title="Central bank holds interest rates steady",
                norm_title="central bank holds interest rates steady",
                seen_at=now,
                category="world_politics",
            ),
        ],
        now_utc=now,
        dedup_days=7,
    )
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    async def fake_fetch(*args: Any, **kwargs: Any) -> FetchSummary:
        return _sample_fetch_summary()

    async def forbid_curate(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("curate_articles must not be called when 0 articles remain after dedup")

    alert_calls: list[tuple[str, str, str]] = []

    async def fake_send_alert(error_summary: str, date_str: str, fallback_url: str, *args: Any) -> dict[str, Any]:
        alert_calls.append((error_summary, date_str, fallback_url))
        return {"errcode": 0, "errmsg": "ok"}

    monkeypatch.setattr(main_mod, "fetch_all_sources", fake_fetch)
    monkeypatch.setattr(main_mod, "curate_articles", forbid_curate)
    monkeypatch.setattr(main_mod, "send_alert", fake_send_alert)

    rc = main_mod.main(["--build-only", "--date", "2026-12-28", "--config", str(cfg_path)])
    assert rc == 1
    assert len(alert_calls) == 1
    assert "deduplication" in alert_calls[0][0].lower()
    assert alert_calls[0][1] == "2026-12-28"
    assert alert_calls[0][2] == "https://github.com/alice/daily-news-push/actions/runs/98765"


def test_live_failure_still_exits_1_if_send_alert_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_all_secrets(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("WECHAT_APP_ID", "wx-app")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret")
    monkeypatch.setenv("WECHAT_OPENID", "wx-openid")
    monkeypatch.setenv("WECHAT_TEMPLATE_ID", "wx-tpl")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/daily-news-push")

    history_path = tmp_path / "seen_history.json"
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    async def fake_fetch(*args: Any, **kwargs: Any) -> FetchSummary:
        raise FetchError("All sources timed out")

    async def broken_alert(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("WeChat unreachable")

    monkeypatch.setattr(main_mod, "fetch_all_sources", fake_fetch)
    monkeypatch.setattr(main_mod, "send_alert", broken_alert)

    rc = main_mod.main(["--build-only", "--date", "2026-12-28", "--config", str(cfg_path)])
    assert rc == 1


def test_alert_only_without_and_with_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _clear_all_secrets(monkeypatch)
    history_path = tmp_path / "seen_history.json"
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    called = False

    async def fake_alert(error_summary: str, date_str: str, fallback_url: str, *args: Any) -> dict[str, Any]:
        nonlocal called
        called = True
        assert error_summary == "GitHub Actions构建或推送失败"
        assert fallback_url == "https://github.com/alice/daily-news-push/actions/runs/555"
        return {"errcode": 0, "errmsg": "ok"}

    monkeypatch.setattr(main_mod, "send_alert", fake_alert)

    # Without credentials -> logs warning and exits 0 cleanly
    with caplog.at_level(logging.WARNING):
        rc_missing = main_mod.main(["--alert-only", "--config", str(cfg_path)])
    assert rc_missing == 0
    assert called is False
    assert "not configured" in caplog.text

    # With credentials -> sends alert and exits 0
    monkeypatch.setenv("WECHAT_APP_ID", "wx-app")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret")
    monkeypatch.setenv("WECHAT_OPENID", "wx-openid")
    monkeypatch.setenv("WECHAT_TEMPLATE_ID", "wx-tpl")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/daily-news-push")
    monkeypatch.setenv("GITHUB_RUN_ID", "555")

    rc_sent = main_mod.main(
        [
            "--alert-only",
            "--date",
            "2026-12-28",
            "--error-msg",
            "GitHub Actions构建或推送失败",
            "--config",
            str(cfg_path),
        ]
    )
    assert rc_sent == 0
    assert called is True


def test_alert_only_accepts_alert_template_id_without_main_template_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_all_secrets(monkeypatch)
    history_path = tmp_path / "seen_history.json"
    reports_dir = tmp_path / "reports"
    cfg_path = _write_test_config(tmp_path, history_path, reports_dir)

    captured: list[tuple[str, str, str, str | None]] = []

    async def fake_alert(
        error_summary: str,
        date_str: str,
        fallback_url: str,
        secrets: Any,
        *args: Any,
    ) -> dict[str, Any]:
        captured.append(
            (error_summary, date_str, fallback_url, secrets.wechat_alert_template_id)
        )
        return {"errcode": 0, "errmsg": "ok"}

    monkeypatch.setattr(main_mod, "send_alert", fake_alert)
    monkeypatch.setenv("WECHAT_APP_ID", "wx-app")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret")
    monkeypatch.setenv("WECHAT_OPENID", "wx-openid")
    monkeypatch.setenv("WECHAT_ALERT_TEMPLATE_ID", "wx-alert-only-tpl")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/daily-news-push")
    monkeypatch.setenv("GITHUB_RUN_ID", "777")

    rc = main_mod.main(
        [
            "--alert-only",
            "--date",
            "2026-12-28",
            "--error-msg",
            "仅告警模板ID测试",
            "--config",
            str(cfg_path),
        ]
    )
    assert rc == 0
    assert captured == [
        (
            "仅告警模板ID测试",
            "2026-12-28",
            "https://github.com/alice/daily-news-push/actions/runs/777",
            "wx-alert-only-tpl",
        )
    ]


def test_mutually_exclusive_cli_modes_rejected() -> None:
    with pytest.raises(SystemExit) as exc_info:
        main_mod.parse_args(["--dry-run", "--build-only"])
    assert exc_info.value.code != 0
