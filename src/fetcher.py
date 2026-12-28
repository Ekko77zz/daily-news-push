from __future__ import annotations

import asyncio
import calendar
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, Mapping, Optional, Sequence

import feedparser
import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, field_validator

if TYPE_CHECKING:
    from src.config_loader import FeedSource, FilterConfig, ScheduleConfig

logger = logging.getLogger(__name__)

MAX_SUMMARY_CHARS = 600
MAX_FULL_RSS_CHARS = 16000
MAX_UNDATED_ENTRIES_PER_SOURCE = 5
_BLOCK_TAGS = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "div", "section", "article")


class FetchError(RuntimeError):
    """Raised when fetching fails across all enabled sources or yields zero articles."""


class RawArticle(BaseModel):
    title: str
    url: str
    source_name: str
    category: Literal["ai_tech", "world_politics"]
    lang: Literal["en", "zh"]
    published_at: datetime
    summary_text: str = ""
    full_rss_text: str = ""
    weight: float = 1.0

    @field_validator("published_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class SourceFetchResult(BaseModel):
    source_name: str
    url: str
    category: Literal["ai_tech", "world_politics"]
    status: Literal["ok", "empty", "error"]
    fetched_count: int = 0
    kept_count: int = 0
    duration_ms: int = 0
    error: Optional[str] = None


class FetchSummary(BaseModel):
    articles: list[RawArticle]
    source_results: list[SourceFetchResult]
    total_sources: int
    ok_sources: int
    empty_sources: int
    failed_sources: int


def strip_html(raw_html: str) -> str:
    """Strip HTML tags/scripts/styles, unescape entities, collapse whitespace, max 600 chars."""
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator=" ")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= MAX_SUMMARY_CHARS:
        return text
    cutoff = MAX_SUMMARY_CHARS - 1
    truncated = text[:cutoff]
    last_space = truncated.rfind(" ")
    if last_space >= cutoff - 60:
        truncated = truncated[:last_space]
    return truncated.rstrip() + "…"


def extract_html_paragraphs(raw_html: str, max_chars: int = MAX_FULL_RSS_CHARS) -> list[str]:
    """Extract clean paragraph-preserved plain text blocks from RSS/Atom HTML content."""
    if not raw_html or not raw_html.strip():
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "form", "nav", "footer"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for blk in soup.find_all(_BLOCK_TAGS):
        blk.insert_before("\n\n")
        blk.insert_after("\n\n")

    raw_text = html.unescape(soup.get_text())
    paragraphs: list[str] = []
    total = 0
    for chunk in re.split(r"\n\s*\n+", raw_text):
        lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in chunk.splitlines()]
        merged = " ".join(ln for ln in lines if ln)
        if not merged:
            continue
        if paragraphs and merged == paragraphs[-1]:
            continue
        if total + len(merged) > max_chars:
            remaining = max_chars - total
            if remaining > 80:
                paragraphs.append(merged[:remaining].rstrip() + "…")
            break
        paragraphs.append(merged)
        total += len(merged)
    return paragraphs


def extract_entry_full_text(entry: Mapping[str, Any]) -> str:
    """Extract the richest paragraph-preserved text available in an RSS/Atom entry."""
    candidates: list[str] = []
    content = entry.get("content")
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
        for item in content:
            if isinstance(item, Mapping):
                val = item.get("value")
                if isinstance(val, str) and val.strip():
                    candidates.append(val)

    for key in ("description", "summary"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)

    best_paragraphs: list[str] = []
    best_len = 0
    for candidate in candidates:
        paras = extract_html_paragraphs(candidate)
        char_len = sum(len(p) for p in paras)
        if char_len > best_len:
            best_len = char_len
            best_paragraphs = paras
    return "\n\n".join(best_paragraphs)


def extract_entry_summary(entry: Mapping[str, Any]) -> str:
    """Extract summary from RSS/Atom entry with fallback to description and content[0].value."""
    candidates: list[str] = []
    for key in ("summary", "description"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            candidates.append(value)

    content = entry.get("content")
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
        if len(content) > 0 and isinstance(content[0], Mapping):
            first_value = content[0].get("value")
            if isinstance(first_value, str) and first_value.strip():
                candidates.append(first_value)

    for candidate in candidates:
        cleaned = strip_html(candidate)
        if cleaned:
            return cleaned
    return ""


def _normalize_dt_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_datetime_string(raw: str) -> Optional[datetime]:
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        dt = parsedate_to_datetime(cleaned)
        if dt is not None:
            return _normalize_dt_utc(dt)
    except (TypeError, ValueError, IndexError, OverflowError):
        pass

    iso_candidate = cleaned
    if iso_candidate.endswith("Z"):
        iso_candidate = iso_candidate[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(iso_candidate)
        return _normalize_dt_utc(dt)
    except ValueError:
        return None


def parse_entry_datetime(
    entry: Mapping[str, Any],
    feed_meta: Mapping[str, Any] | None = None,
) -> Optional[datetime]:
    """Parse entry published/updated timestamp into a UTC-aware datetime, or None if missing/invalid."""
    del feed_meta  # Reserved for caller compatibility; undated entries are tracked per source.

    for parsed_key in ("published_parsed", "updated_parsed"):
        parsed_struct = entry.get(parsed_key)
        if parsed_struct is not None:
            try:
                ts = calendar.timegm(parsed_struct[:9])
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue

    for str_key in ("published", "updated"):
        raw_val = entry.get(str_key)
        if isinstance(raw_val, str) and raw_val.strip():
            dt = _parse_datetime_string(raw_val)
            if dt is not None:
                return dt

    return None


def is_blocked(text: str, blocked_keywords: Sequence[str]) -> bool:
    """Case-insensitive substring check against blocked keywords."""
    if not text or not blocked_keywords:
        return False
    lowered = text.lower()
    for keyword in blocked_keywords:
        kw = keyword.strip().lower()
        if kw and kw in lowered:
            return True
    return False


def parse_feed_bytes(
    content: bytes,
    source: FeedSource,
    *,
    now_utc: datetime,
    lookback_hours: int,
    blocked_keywords: Sequence[str],
    max_items: int,
) -> tuple[list[RawArticle], int]:
    """Parse raw RSS/Atom bytes for a single source and return (kept_articles, total_raw_entries)."""
    effective_now = _normalize_dt_utc(now_utc)
    cutoff = effective_now - timedelta(hours=lookback_hours)

    parsed = feedparser.parse(content)
    entries = list(parsed.get("entries") or [])
    bozo = bool(parsed.get("bozo", False))

    if bozo and len(entries) == 0:
        exc = parsed.get("bozo_exception")
        raise ValueError(f"Malformed feed for {source.name}: {exc or 'no entries parsed'}")
    if bozo and len(entries) > 0:
        logger.warning(
            "Feed %s reported bozo warning (%s) with %d entries; continuing",
            source.name,
            parsed.get("bozo_exception"),
            len(entries),
        )

    feed_meta = parsed.get("feed")
    kept: list[RawArticle] = []
    undated_count = 0

    for entry in entries:
        raw_title = entry.get("title")
        title = strip_html(str(raw_title or "")) if raw_title else ""
        link = str(entry.get("link") or "").strip()

        if not title or not link.lower().startswith(("http://", "https://")):
            continue

        published_at = parse_entry_datetime(entry, feed_meta=feed_meta)
        if published_at is None:
            if undated_count >= MAX_UNDATED_ENTRIES_PER_SOURCE:
                continue
            undated_count += 1
            published_at = effective_now
        elif published_at < cutoff:
            continue

        summary_text = extract_entry_summary(entry)
        full_rss_text = extract_entry_full_text(entry)
        if is_blocked(f"{title} {summary_text}", blocked_keywords):
            continue

        kept.append(
            RawArticle(
                title=title,
                url=link,
                source_name=source.name,
                category=source.category,
                lang=source.lang,
                published_at=published_at,
                summary_text=summary_text,
                full_rss_text=full_rss_text,
                weight=source.weight,
            )
        )

    kept.sort(key=lambda item: item.published_at, reverse=True)
    return kept[:max_items], len(entries)


async def _fetch_single_source(
    source: FeedSource,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    *,
    now_utc: datetime,
    lookback_hours: int,
    blocked_keywords: Sequence[str],
    max_items: int,
    default_timeout: float,
) -> tuple[list[RawArticle], SourceFetchResult]:
    start = perf_counter()
    timeout = source.timeout_seconds if source.timeout_seconds is not None else default_timeout
    async with semaphore:
        try:
            response = await client.get(source.url, timeout=timeout)
            response.raise_for_status()
            kept, total_raw = parse_feed_bytes(
                response.content,
                source,
                now_utc=now_utc,
                lookback_hours=lookback_hours,
                blocked_keywords=blocked_keywords,
                max_items=max_items,
            )
            duration_ms = int((perf_counter() - start) * 1000)
            status: Literal["ok", "empty", "error"] = "ok" if kept else "empty"
            return kept, SourceFetchResult(
                source_name=source.name,
                url=source.url,
                category=source.category,
                status=status,
                fetched_count=total_raw,
                kept_count=len(kept),
                duration_ms=duration_ms,
                error=None,
            )
        except Exception as exc:
            duration_ms = int((perf_counter() - start) * 1000)
            logger.warning("Source %s (%s) failed: %s", source.name, source.url, exc)
            return [], SourceFetchResult(
                source_name=source.name,
                url=source.url,
                category=source.category,
                status="error",
                fetched_count=0,
                kept_count=0,
                duration_ms=duration_ms,
                error=str(exc),
            )


async def fetch_all_sources(
    sources: Sequence[FeedSource],
    filters: FilterConfig,
    schedule: ScheduleConfig,
    *,
    client: httpx.AsyncClient | None = None,
    now_utc: datetime | None = None,
    default_timeout: float = 15.0,
    max_concurrency: int = 10,
) -> FetchSummary:
    """Concurrently fetch all enabled RSS/Atom sources with per-source timeout & isolation."""
    enabled_sources = [src for src in sources if src.enabled]
    effective_now = _normalize_dt_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    semaphore = asyncio.Semaphore(max(1, max_concurrency))

    async def _run_with_client(active_client: httpx.AsyncClient) -> list[tuple[list[RawArticle], SourceFetchResult]]:
        tasks = [
            _fetch_single_source(
                source,
                active_client,
                semaphore,
                now_utc=effective_now,
                lookback_hours=schedule.lookback_hours,
                blocked_keywords=filters.blocked_keywords,
                max_items=filters.max_items_per_source,
                default_timeout=default_timeout,
            )
            for source in enabled_sources
        ]
        if not tasks:
            return []
        return await asyncio.gather(*tasks)

    if client is not None:
        outcomes = await _run_with_client(client)
    else:
        headers = {"User-Agent": "DailyNewsPush/1.0 (+https://github.com)"}
        async with httpx.AsyncClient(follow_redirects=True, headers=headers) as internal_client:
            outcomes = await _run_with_client(internal_client)

    articles: list[RawArticle] = []
    source_results: list[SourceFetchResult] = []
    for kept, result in outcomes:
        articles.extend(kept)
        source_results.append(result)

    if len(articles) == 0:
        raise FetchError("No articles fetched across all enabled sources")

    ok_sources = sum(1 for r in source_results if r.status == "ok")
    empty_sources = sum(1 for r in source_results if r.status == "empty")
    failed_sources = sum(1 for r in source_results if r.status == "error")

    return FetchSummary(
        articles=articles,
        source_results=source_results,
        total_sources=len(enabled_sources),
        ok_sources=ok_sources,
        empty_sources=empty_sources,
        failed_sources=failed_sources,
    )
