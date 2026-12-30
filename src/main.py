"""CLI entrypoint and pipeline orchestration for daily-news-push."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time as monotonic_time
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

import httpx

from src.config_loader import (
    AppConfig,
    ConfigError,
    ScheduleConfig,
    SecretsConfig,
    build_report_url,
    derive_pages_base_url,
    load_config,
    validate_runtime_secrets,
)
from src.article_extractor import enrich_report_with_full_text
from src.curator import CuratedReport, WeChatCardFields, curate_articles
from src.dedup import (
    deduplicate_articles,
    load_history,
    merge_history_with_report,
    save_history,
)
from src.fetcher import FetchError, fetch_all_sources
from src.notifier import configure_http_logging, send_alert, send_daily_report
from src.renderer import render_report_html, write_report_files

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    """Configure application logs without raw HTTP request URLs."""
    configure_http_logging()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for full, dry-run, build-only, notify-only, or alert-only runs."""
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="每日微信新闻早报构建与定时推送流水线",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="本地试跑：抓取、去重、AI 编译并渲染 HTML，不推送微信、不等待、不写入历史",
    )
    mode_group.add_argument(
        "--build-only",
        action="store_true",
        help="仅构建：抓取、编译、渲染 HTML、保存去重历史并输出 .meta.json",
    )
    mode_group.add_argument(
        "--notify-only",
        action="store_true",
        help="仅推送：读取 .meta.json，轮询网页 HTTP 200，卡点等待后发送微信卡片",
    )
    mode_group.add_argument(
        "--alert-only",
        action="store_true",
        help="仅告警：发送失败告警微信卡片（未配置微信凭证时记录警告并正常退出 0）",
    )

    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="跳过等待 target_push_time（北京时间 09:00:00）",
    )
    parser.add_argument(
        "--skip-page-check",
        action="store_true",
        help="跳过远程 report_url HTTP 200 轮询检查",
    )
    parser.add_argument(
        "--date",
        dest="date_str",
        default=None,
        help="指定目标日期 YYYY-MM-DD（默认按 schedule.timezone 当日）",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="配置文件路径（默认 config.yaml）",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="覆盖配置中的输出目录 reports_dir",
    )
    parser.add_argument(
        "--error-msg",
        default="流水线运行异常，请检查运行日志",
        help="--alert-only 模式下附带的异常描述",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def _has_wechat_credentials(secrets: SecretsConfig, *, for_alert: bool = False) -> bool:
    template_id = (
        (secrets.wechat_alert_template_id or secrets.wechat_template_id)
        if for_alert
        else secrets.wechat_template_id
    )
    return bool(
        secrets.wechat_app_id
        and secrets.wechat_app_secret
        and secrets.wechat_openid
        and template_id
    )


def _resolve_date_str(explicit_date: str | None, tz_name: str) -> str:
    if explicit_date is not None:
        cleaned = explicit_date.strip()
        try:
            return date.fromisoformat(cleaned).isoformat()
        except ValueError as exc:
            raise ConfigError(f"Invalid --date value '{explicit_date}', expected YYYY-MM-DD") from exc
    return datetime.now(ZoneInfo(tz_name)).date().isoformat()


def build_actions_fallback_url(
    config: AppConfig,
    secrets: SecretsConfig,
    env: Mapping[str, str] | None = None,
) -> str:
    """Derive GitHub Actions run URL (or pages fallback) for alert cards."""
    effective_env = env if env is not None else os.environ
    gh_repo = (effective_env.get("GITHUB_REPOSITORY") or "").strip()
    gh_run_id = (effective_env.get("GITHUB_RUN_ID") or "").strip()

    if gh_repo and gh_run_id:
        return f"https://github.com/{gh_repo}/actions/runs/{gh_run_id}"
    if gh_repo:
        return f"https://github.com/{gh_repo}/actions"
    return derive_pages_base_url(config, secrets, env=effective_env, allow_local_fallback=True)


def compute_wait_seconds(
    now_local: datetime,
    target_time_str: str,
    max_wait_minutes: int,
) -> float:
    """Compute seconds to wait until target_time_str today, guarding against out-of-window hangs."""
    target_t = time.fromisoformat(target_time_str)
    target_dt = datetime.combine(now_local.date(), target_t, tzinfo=now_local.tzinfo)
    if now_local >= target_dt:
        return 0.0

    delta = (target_dt - now_local).total_seconds()
    max_wait_seconds = max_wait_minutes * 60
    if delta > max_wait_seconds:
        logger.warning(
            "Target push time is %.1f min away, exceeding max_wait_minutes=%d; skipping wait",
            delta / 60.0,
            max_wait_minutes,
        )
        return 0.0
    return delta


async def wait_until_target_time(
    schedule: ScheduleConfig,
    *,
    sleep_fn: Callable[[float], Any] = asyncio.sleep,
    now_fn: Callable[[], datetime] | None = None,
) -> float:
    """Wait until schedule.target_push_time in schedule.timezone if within max_wait_minutes."""
    tz = ZoneInfo(schedule.timezone)
    if now_fn is None:
        now_local = datetime.now(tz)
    else:
        candidate = now_fn()
        now_local = candidate.replace(tzinfo=tz) if candidate.tzinfo is None else candidate.astimezone(tz)

    wait_seconds = compute_wait_seconds(
        now_local,
        schedule.target_push_time,
        schedule.max_wait_minutes,
    )
    if wait_seconds > 0:
        logger.info(
            "Waiting %.1f seconds until %s (%s)...",
            wait_seconds,
            schedule.target_push_time,
            schedule.timezone,
        )
        await sleep_fn(wait_seconds)
    return wait_seconds


async def poll_url_until_ready(
    url: str,
    *,
    timeout_seconds: int = 300,
    interval_seconds: int = 10,
    client: httpx.AsyncClient | None = None,
    sleep_fn: Callable[[float], Any] = asyncio.sleep,
) -> bool:
    """Poll report_url until HTTP 200 or timeout_seconds elapses."""
    if not url or not url.lower().startswith(("http://", "https://")):
        logger.warning("Skipping page readiness poll for non-HTTP URL: %s", url)
        return False

    async def _poll_with_client(active_client: httpx.AsyncClient) -> bool:
        start_mono = monotonic_time.monotonic()
        simulated_elapsed = 0.0
        attempt = 0

        while True:
            attempt += 1
            try:
                response = await active_client.get(url, timeout=10.0)
                if response.status_code == 200:
                    logger.info("Report URL is ready (HTTP 200) on attempt %d: %s", attempt, url)
                    return True
                logger.info(
                    "Poll attempt %d for %s returned HTTP %d",
                    attempt,
                    url,
                    response.status_code,
                )
            except httpx.RequestError as exc:
                logger.info("Poll attempt %d for %s encountered request error: %s", attempt, url, exc)

            real_elapsed = monotonic_time.monotonic() - start_mono
            elapsed = max(real_elapsed, simulated_elapsed)
            if timeout_seconds <= 0 or elapsed >= timeout_seconds:
                logger.warning(
                    "Timed out after %ds waiting for HTTP 200 at %s",
                    timeout_seconds,
                    url,
                )
                return False

            sleep_for = min(float(max(1, interval_seconds)), float(timeout_seconds) - elapsed)
            if sleep_for <= 0:
                logger.warning(
                    "Timed out after %ds waiting for HTTP 200 at %s",
                    timeout_seconds,
                    url,
                )
                return False
            await sleep_fn(sleep_for)
            simulated_elapsed += sleep_for

    if client is not None:
        return await _poll_with_client(client)

    async with httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": "DailyNewsPush/1.0 (+https://github.com)"},
    ) as internal_client:
        return await _poll_with_client(internal_client)


def _write_meta_files(
    output_dir: Path,
    report: CuratedReport,
    report_url: str,
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date_str": report.date_str,
        "report_url": report_url,
        "card": report.card.model_dump(mode="json"),
        "highlights": list(report.highlights),
        "reading_minutes": report.reading_minutes,
        "generated_at": report.generated_at,
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    dated_meta_path = output_dir / f"{report.date_str}.meta.json"
    latest_meta_path = output_dir / "latest.meta.json"
    dated_meta_path.write_text(serialized, encoding="utf-8")
    latest_meta_path.write_text(serialized, encoding="utf-8")
    return dated_meta_path, latest_meta_path


def _load_meta_file(output_dir: Path, explicit_date: str | None) -> tuple[CuratedReport, str]:
    meta_path = (
        output_dir / f"{explicit_date}.meta.json"
        if explicit_date is not None
        else output_dir / "latest.meta.json"
    )
    if not meta_path.is_file():
        raise FileNotFoundError(f"Report metadata file not found: {meta_path}")

    raw_data = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        raise ValueError(f"Invalid metadata JSON structure in {meta_path}")

    date_str = str(raw_data["date_str"])
    report_url = str(raw_data["report_url"])
    card = WeChatCardFields.model_validate(raw_data["card"])
    raw_highlights = raw_data.get("highlights")
    highlights = (
        [str(item) for item in raw_highlights if str(item).strip()]
        if isinstance(raw_highlights, list)
        else []
    )
    if not highlights:
        highlights = [card.summary or "每日早报"]

    reading_minutes = int(raw_data.get("reading_minutes") or 4)
    reading_minutes = max(1, min(15, reading_minutes))
    generated_at = str(raw_data.get("generated_at") or datetime.now(timezone.utc).isoformat())

    report = CuratedReport(
        date_str=date_str,
        highlights=highlights,
        ai_tech=[],
        world_politics=[],
        card=card,
        reading_minutes=reading_minutes,
        generated_at=generated_at,
    )
    return report, report_url


async def _build_pipeline(
    app_config: AppConfig,
    secrets: SecretsConfig,
    *,
    date_str: str,
    output_dir: Path,
    dry_run: bool,
) -> tuple[CuratedReport, str, Path]:
    base_url = derive_pages_base_url(
        app_config,
        secrets,
        allow_local_fallback=dry_run,
    )
    report_url = build_report_url(base_url, date_str)

    now_utc = datetime.now(timezone.utc)
    fetch_summary = await fetch_all_sources(
        app_config.sources,
        app_config.filters,
        app_config.schedule,
        now_utc=now_utc,
    )
    logger.info(
        "Fetched %d articles from %d/%d sources (%d empty, %d failed)",
        len(fetch_summary.articles),
        fetch_summary.ok_sources,
        fetch_summary.total_sources,
        fetch_summary.empty_sources,
        fetch_summary.failed_sources,
    )

    history = load_history(
        app_config.history_file,
        now_utc=now_utc,
        dedup_days=app_config.filters.dedup_days,
    )
    dedup_result = deduplicate_articles(
        fetch_summary.articles,
        history,
        similarity_threshold=app_config.filters.title_similarity_threshold,
    )
    logger.info(
        "Deduplication kept %d articles (dropped: %d history URL, %d history title, %d batch URL)",
        len(dedup_result.kept),
        dedup_result.dropped_history_url,
        dedup_result.dropped_history_title,
        dedup_result.dropped_batch_url,
    )
    if len(dedup_result.kept) == 0:
        raise FetchError("All fetched articles were filtered out by deduplication")

    report = await curate_articles(
        dedup_result.kept,
        date_str,
        app_config,
        secrets,
    )
    report = await enrich_report_with_full_text(
        report,
        fetch_summary.articles,
        app_config,
        secrets,
    )
    html_content = render_report_html(report, site_title=app_config.site_title)
    report_path = write_report_files(
        report,
        html_content,
        output_dir,
        site_title=app_config.site_title,
    )
    logger.info("Rendered daily report HTML to %s", report_path)

    if not dry_run:
        updated_history = merge_history_with_report(
            history,
            report,
            fetch_summary.articles,
            now_utc=now_utc,
            dedup_days=app_config.filters.dedup_days,
        )
        save_history(
            app_config.history_file,
            updated_history,
            now_utc=now_utc,
            dedup_days=app_config.filters.dedup_days,
        )
        _write_meta_files(output_dir, report, report_url)
        logger.info("Saved seen_history.json and sidecar metadata for %s", date_str)

    return report, report_url, report_path


async def _notify_pipeline(
    app_config: AppConfig,
    secrets: SecretsConfig,
    report: CuratedReport,
    report_url: str,
    *,
    skip_page_check: bool,
    no_wait: bool,
) -> dict[str, Any]:
    if not skip_page_check:
        ready = await poll_url_until_ready(
            report_url,
            timeout_seconds=app_config.schedule.page_poll_timeout_seconds,
            interval_seconds=app_config.schedule.page_poll_interval_seconds,
        )
        if not ready:
            logger.warning(
                "Proceeding with WeChat notification despite page check timeout for %s",
                report_url,
            )

    if not no_wait:
        await wait_until_target_time(app_config.schedule)

    result = await send_daily_report(
        report,
        report_url,
        secrets,
        app_config.wechat,
    )
    logger.info("WeChat daily report sent successfully")
    return result


async def run_async(args: argparse.Namespace) -> int:
    """Execute the requested CLI mode asynchronously and return exit code."""
    app_config: AppConfig | None = None
    secrets: SecretsConfig | None = None
    resolved_date: str | None = None

    try:
        app_config, secrets = load_config(args.config)
        output_dir = Path(args.output_dir) if args.output_dir else Path(app_config.reports_dir)
        explicit_date = (
            _resolve_date_str(args.date_str, app_config.schedule.timezone)
            if args.date_str is not None
            else None
        )
        resolved_date = explicit_date or _resolve_date_str(None, app_config.schedule.timezone)

        if args.alert_only:
            if not _has_wechat_credentials(secrets, for_alert=True):
                logger.warning(
                    "WeChat credentials are not configured; skipping --alert-only notification and exiting 0"
                )
                return 0
            fallback_url = build_actions_fallback_url(app_config, secrets)
            await send_alert(
                args.error_msg,
                resolved_date,
                fallback_url,
                secrets,
                app_config.wechat,
            )
            logger.info("WeChat alert sent successfully for %s", resolved_date)
            return 0

        if args.dry_run:
            validate_runtime_secrets(
                secrets,
                require_ai=True,
                require_wechat=False,
                ai_provider=app_config.ai.provider,
            )
            await _build_pipeline(
                app_config,
                secrets,
                date_str=resolved_date,
                output_dir=output_dir,
                dry_run=True,
            )
            return 0

        if args.build_only:
            validate_runtime_secrets(
                secrets,
                require_ai=True,
                require_wechat=False,
                ai_provider=app_config.ai.provider,
            )
            await _build_pipeline(
                app_config,
                secrets,
                date_str=resolved_date,
                output_dir=output_dir,
                dry_run=False,
            )
            return 0

        if args.notify_only:
            validate_runtime_secrets(
                secrets,
                require_ai=False,
                require_wechat=True,
                ai_provider=app_config.ai.provider,
            )
            report, report_url = _load_meta_file(output_dir, explicit_date)
            resolved_date = report.date_str
            await _notify_pipeline(
                app_config,
                secrets,
                report,
                report_url,
                skip_page_check=args.skip_page_check,
                no_wait=args.no_wait,
            )
            return 0

        # Default: full single-process pipeline
        validate_runtime_secrets(
            secrets,
            require_ai=True,
            require_wechat=True,
            ai_provider=app_config.ai.provider,
        )
        report, report_url, _ = await _build_pipeline(
            app_config,
            secrets,
            date_str=resolved_date,
            output_dir=output_dir,
            dry_run=False,
        )
        await _notify_pipeline(
            app_config,
            secrets,
            report,
            report_url,
            skip_page_check=args.skip_page_check,
            no_wait=args.no_wait,
        )
        return 0

    except Exception as exc:
        logger.exception("Pipeline execution failed: %s", exc)
        is_live_mode = not args.dry_run and not args.alert_only
        if (
            is_live_mode
            and app_config is not None
            and secrets is not None
            and _has_wechat_credentials(secrets, for_alert=True)
        ):
            alert_date = resolved_date or datetime.now(timezone.utc).date().isoformat()
            fallback_url = build_actions_fallback_url(app_config, secrets)
            try:
                await send_alert(
                    str(exc),
                    alert_date,
                    fallback_url,
                    secrets,
                    app_config.wechat,
                )
            except Exception:
                logger.exception("Failed to deliver WeChat failure alert")
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Synchronous CLI entrypoint."""
    configure_logging()
    args = parse_args(argv)
    return asyncio.run(run_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
