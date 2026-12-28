"""URL normalization, CJK+English title similarity, and 7-day history deduplication."""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from src.curator import CuratedReport
    from src.fetcher import RawArticle

logger = logging.getLogger(__name__)

TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "spm",
        "from",
        "ref",
        "source",
        "si",
        "_hsenc",
        "_hsmi",
    }
)

_TRAILING_MEDIA_RE = re.compile(r"\s+(?:-|–|—|\||_)\s*[^-–—|_]{1,40}$")
_NON_CONTENT_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]+")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class HistoryEntry(BaseModel):
    """Persisted fingerprint of a previously published news item."""

    url: str
    title: str
    norm_title: str
    seen_at: datetime
    category: Literal["ai_tech", "world_politics"]

    @field_validator("seen_at")
    @classmethod
    def _coerce_utc(cls, v: datetime) -> datetime:
        return _ensure_utc(v)


class DedupResult(BaseModel):
    """Result of cross-day history and in-batch URL deduplication."""

    kept: list[Any] = Field(default_factory=list)
    dropped_history_url: int = 0
    dropped_history_title: int = 0
    dropped_batch_url: int = 0


def normalize_url(url: str) -> str:
    """Normalize a URL for reliable deduplication across tracking params and formatting."""
    raw = url.strip()
    if not raw:
        return ""

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if not scheme or not host:
        return raw

    if host.startswith("www."):
        host = host[4:]

    try:
        port = parts.port
    except ValueError:
        port = None

    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None

    formatted_host = f"[{host}]" if ":" in host else host
    netloc = f"{formatted_host}:{port}" if port is not None else formatted_host

    path = parts.path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    filtered_query.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(filtered_query, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def normalize_title(title: str) -> str:
    """Normalize a Chinese or English headline for similarity comparison."""
    text = unicodedata.normalize("NFKC", title).lower().strip()
    if not text:
        return ""
    text = _TRAILING_MEDIA_RE.sub("", text).strip()
    text = _NON_CONTENT_RE.sub(" ", text)
    return " ".join(text.split())


def _tokenize_title(norm_text: str) -> set[str]:
    tokens: set[str] = set(_ASCII_TOKEN_RE.findall(norm_text))
    for run in _CJK_RUN_RE.findall(norm_text):
        if len(run) == 1:
            tokens.add(run)
        else:
            for idx in range(len(run) - 1):
                tokens.add(run[idx : idx + 2])
    return tokens


def title_similarity(title_a: str, title_b: str) -> float:
    """Compute similarity in [0.0, 1.0] combining SequenceMatcher and CJK+ASCII Jaccard."""
    norm_a = normalize_title(title_a)
    norm_b = normalize_title(title_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0

    seq_ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    tokens_a = _tokenize_title(norm_a)
    tokens_b = _tokenize_title(norm_b)
    union = tokens_a | tokens_b
    jaccard = (len(tokens_a & tokens_b) / len(union)) if union else 0.0

    return round(max(seq_ratio, jaccard), 4)


def load_history(
    path: str | Path,
    *,
    now_utc: datetime | None = None,
    dedup_days: int = 7,
) -> list[HistoryEntry]:
    """Load and prune the seen_history.json store; fail-safe on missing/corrupt files."""
    file_path = Path(path)
    if not file_path.is_file():
        return []

    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Failed to read history file %s: %s", file_path, exc)
        return []

    if not raw_text.strip():
        return []

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        logger.warning("Corrupt JSON in history file %s; ignoring history: %s", file_path, exc)
        return []

    if isinstance(payload, dict):
        raw_items = payload.get("items", [])
    elif isinstance(payload, list):
        raw_items = payload
    else:
        logger.warning("Unexpected JSON structure in %s; ignoring history", file_path)
        return []

    if not isinstance(raw_items, list):
        logger.warning("Invalid 'items' field in %s; ignoring history", file_path)
        return []

    now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    cutoff = now - timedelta(days=dedup_days)

    entries: list[HistoryEntry] = []
    for raw_item in raw_items:
        try:
            entry = HistoryEntry.model_validate(raw_item)
        except Exception as exc:
            logger.warning("Skipping invalid history entry in %s: %s", file_path, exc)
            continue
        if entry.seen_at >= cutoff:
            entries.append(entry)

    return entries


def _prune_and_dedup_entries(
    entries: Sequence[HistoryEntry],
    *,
    now_utc: datetime,
    dedup_days: int,
) -> list[HistoryEntry]:
    cutoff = now_utc - timedelta(days=dedup_days)
    by_url: dict[str, HistoryEntry] = {}

    for entry in entries:
        seen_at = _ensure_utc(entry.seen_at)
        if seen_at < cutoff:
            continue
        norm_u = normalize_url(entry.url)
        if not norm_u:
            continue
        normalized_entry = HistoryEntry(
            url=norm_u,
            title=entry.title,
            norm_title=entry.norm_title or normalize_title(entry.title),
            seen_at=seen_at,
            category=entry.category,
        )
        existing = by_url.get(norm_u)
        if existing is None or normalized_entry.seen_at > existing.seen_at:
            by_url[norm_u] = normalized_entry

    return sorted(by_url.values(), key=lambda item: item.seen_at, reverse=True)


def save_history(
    path: str | Path,
    entries: Sequence[HistoryEntry],
    *,
    now_utc: datetime | None = None,
    dedup_days: int = 7,
) -> None:
    """Prune, deduplicate, and atomically write seen_history.json."""
    now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    cleaned = _prune_and_dedup_entries(entries, now_utc=now, dedup_days=dedup_days)

    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "version": 1,
        "updated_at": now.isoformat(),
        "items": [entry.model_dump(mode="json") for entry in cleaned],
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        prefix=".seen_history_",
        suffix=".tmp",
        dir=str(file_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
        os.replace(tmp_name, file_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def deduplicate_articles(
    articles: Sequence[RawArticle],
    history: Sequence[HistoryEntry],
    *,
    similarity_threshold: float = 0.78,
) -> DedupResult:
    """Filter out historical duplicates and exact in-batch URL duplicates.

    Different sources reporting the same event within the current batch are retained
    so the AI curator can perform cross-source merging.
    """
    history_urls = {normalize_url(item.url) for item in history if item.url}
    history_titles = [item.title for item in history if item.title]

    kept: list[Any] = []
    batch_url_index: dict[str, int] = {}
    dropped_history_url = 0
    dropped_history_title = 0
    dropped_batch_url = 0

    for article in articles:
        norm_u = normalize_url(article.url)

        if history_urls and norm_u in history_urls:
            dropped_history_url += 1
            continue

        if history_titles:
            max_sim = max(title_similarity(article.title, h_title) for h_title in history_titles)
            if max_sim >= similarity_threshold:
                dropped_history_title += 1
                continue

        if norm_u in batch_url_index:
            existing_idx = batch_url_index[norm_u]
            existing_weight = float(getattr(kept[existing_idx], "weight", 1.0))
            current_weight = float(getattr(article, "weight", 1.0))
            if current_weight > existing_weight:
                kept[existing_idx] = article
            dropped_batch_url += 1
            continue

        batch_url_index[norm_u] = len(kept)
        kept.append(article)

    return DedupResult(
        kept=kept,
        dropped_history_url=dropped_history_url,
        dropped_history_title=dropped_history_title,
        dropped_batch_url=dropped_batch_url,
    )


def merge_history_with_report(
    history: Sequence[HistoryEntry],
    report: CuratedReport,
    raw_articles: Sequence[RawArticle],
    *,
    now_utc: datetime | None = None,
    dedup_days: int = 7,
) -> list[HistoryEntry]:
    """Merge curated report items and matched multi-source raw articles into history."""
    now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
    cutoff = now - timedelta(days=dedup_days)

    by_url: dict[str, HistoryEntry] = {}
    for entry in history:
        seen_at = _ensure_utc(entry.seen_at)
        if seen_at < cutoff:
            continue
        norm_u = normalize_url(entry.url)
        if not norm_u:
            continue
        existing = by_url.get(norm_u)
        if existing is None or seen_at > existing.seen_at:
            by_url[norm_u] = HistoryEntry(
                url=norm_u,
                title=entry.title,
                norm_title=entry.norm_title or normalize_title(entry.title),
                seen_at=seen_at,
                category=entry.category,
            )

    curated_items = list(report.ai_tech) + list(report.world_politics)
    for item in curated_items:
        item_norm = normalize_url(item.url)
        if item_norm:
            by_url[item_norm] = HistoryEntry(
                url=item_norm,
                title=item.title,
                norm_title=normalize_title(item.title),
                seen_at=now,
                category=item.category,
            )

        item_sources = set(item.sources)
        for raw in raw_articles:
            raw_norm = normalize_url(raw.url)
            if not raw_norm:
                continue
            url_matched = bool(item_norm and raw_norm == item_norm)
            source_title_matched = (
                raw.source_name in item_sources
                and title_similarity(raw.title, item.title) >= 0.55
            )
            if url_matched or source_title_matched:
                # Preserve curated Chinese headline on the primary item URL; record secondary URLs with raw title.
                if raw_norm == item_norm and item_norm in by_url:
                    continue
                by_url[raw_norm] = HistoryEntry(
                    url=raw_norm,
                    title=raw.title,
                    norm_title=normalize_title(raw.title),
                    seen_at=now,
                    category=item.category,
                )

    return sorted(by_url.values(), key=lambda entry: entry.seen_at, reverse=True)
