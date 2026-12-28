"""Full-text article extraction, Google News URL decoding, anti-scrape filtering, and EN->ZH translation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import warnings
from typing import TYPE_CHECKING, Any, Optional, Sequence
from urllib.parse import urlsplit

import httpx
import trafilatura
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
from google import genai
from pydantic import BaseModel, Field, ValidationError

from src.config_loader import AppConfig, SecretsConfig
from src.dedup import normalize_url, title_similarity
from src.fetcher import extract_html_paragraphs

if TYPE_CHECKING:
    from src.curator import CuratedItem, CuratedReport
    from src.fetcher import RawArticle

logger = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_ALPHA_RE = re.compile(r"[A-Za-z]")
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)

MAX_ARTICLE_CHARS = 9000
MAX_PARAGRAPHS = 36
MIN_CJK_CHARS = 160
MIN_TOTAL_CHARS = 420

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Anti-bot, WAF, captcha, and paywall gate phrases
_ANTI_BOT_OR_PAYWALL_MARKERS = (
    "正在进行安全检测",
    "为保障您的访问安全",
    "安全验证",
    "人机验证",
    "滑动验证",
    "请完成验证",
    "请开启javascript",
    "enable javascript",
    "turn on javascript",
    "verify you are human",
    "checking your browser",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "403 forbidden",
    "request blocked",
    "subscribe to continue reading",
    "subscribe to read",
    "this article is for subscribers",
    "already a subscriber? sign in",
    "解锁全文",
    "付费阅读全文",
    "订阅后继续阅读",
    "开通会员继续阅读",
    "请登录后查看全文",
    "打开app阅读全文",
)

_BOILERPLATE_LINE_PATTERNS = (
    re.compile(r"^(read more|continue reading|related articles?|sign up for our newsletter)\b", re.I),
    re.compile(r"^the post .+ appeared first on .+$", re.I),
    re.compile(r"^(责任编辑|编辑|校对|审核|统筹)[:：\s]?\S{1,20}$"),
    re.compile(r"^(打开|下载).{0,12}(APP|客户端).{0,15}$", re.I),
    re.compile(r"^(点击查看原文|阅读原文|查看原文|延伸阅读)[:：]?$"),
)


class TranslatedArticleEntry(BaseModel):
    """Single translated article entry returned by LLM structured output."""

    item_id: int = Field(description="Exact integer item_id from input")
    paragraphs: list[str] = Field(
        description="Complete Simplified Chinese translation split into clean paragraphs"
    )


class TranslatedBatchPayload(BaseModel):
    """Batch translation payload returned by LLM structured output."""

    articles: list[TranslatedArticleEntry]


def is_google_news_url(url: str) -> bool:
    """Return True if url is a Google News RSS redirect wrapper."""
    parsed = urlsplit((url or "").strip())
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    return host.endswith("news.google.com") and ("/articles/" in path or "/read/" in path)


async def decode_google_news_url(url: str, *, timeout_seconds: float = 8.0) -> str:
    """Decode a Google News RSS wrapper URL into the real publisher URL when possible."""
    if not is_google_news_url(url):
        return url

    def _sync_decode() -> str:
        from googlenewsdecoder import gnewsdecoder

        result = gnewsdecoder(url, interval=0)
        if isinstance(result, dict) and result.get("success") and result.get("decoded_url"):
            decoded = str(result["decoded_url"]).strip()
            parsed = urlsplit(decoded)
            if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
                return decoded
        return url

    try:
        return await asyncio.wait_for(asyncio.to_thread(_sync_decode), timeout=timeout_seconds)
    except Exception as exc:
        logger.debug("Failed to decode Google News URL %s: %s", url, exc)
        return url


def clean_paragraphs(raw_paragraphs: Sequence[str]) -> list[str]:
    """Normalize whitespace, drop boilerplate lines, deduplicate, and bound length."""
    cleaned: list[str] = []
    seen: set[str] = set()
    total_chars = 0

    for para in raw_paragraphs:
        for sub in str(para or "").splitlines():
            text = re.sub(r"\s+", " ", sub).strip()
            if len(text) < 4:
                continue
            if any(pat.match(text) for pat in _BOILERPLATE_LINE_PATTERNS):
                continue
            dedup_key = text.lower()
            if dedup_key in seen and len(text) < 120:
                continue
            seen.add(dedup_key)

            if total_chars + len(text) > MAX_ARTICLE_CHARS:
                remaining = MAX_ARTICLE_CHARS - total_chars
                if remaining >= 120:
                    cleaned.append(text[:remaining].rstrip() + "…")
                return cleaned[:MAX_PARAGRAPHS]

            cleaned.append(text)
            total_chars += len(text)
            if len(cleaned) >= MAX_PARAGRAPHS:
                return cleaned

    return cleaned


def contains_antibot_or_paywall(paragraphs: Sequence[str]) -> bool:
    """Detect WAF challenge pages, captchas, or hard paywall stubs."""
    joined = "\n".join(paragraphs).strip()
    if not joined:
        return True
    lowered = joined.lower()
    # Short or medium pages matching WAF/paywall markers are blocked stubs
    if len(joined) < 1600:
        for marker in _ANTI_BOT_OR_PAYWALL_MARKERS:
            if marker in lowered:
                return True
    # Even on longer pages, if the first two paragraphs are a WAF security challenge
    head_lower = "\n".join(paragraphs[:2]).lower()
    for hard_waf in ("正在进行安全检测", "为保障您的访问安全", "verify you are human", "checking your browser"):
        if hard_waf in head_lower:
            return True
    return False


def is_valid_full_text(paragraphs: Sequence[str], *, summary: str = "") -> bool:
    """Verify extracted paragraphs represent genuine full article content rather than a stub."""
    cleaned = clean_paragraphs(paragraphs)
    if not cleaned:
        return False
    if contains_antibot_or_paywall(cleaned):
        return False

    joined = "".join(cleaned)
    cjk_count = len(_CJK_RE.findall(joined))
    total_chars = len(joined)

    if cjk_count < MIN_CJK_CHARS and total_chars < MIN_TOTAL_CHARS:
        return False

    summary_len = len((summary or "").strip())
    if summary_len > 0 and cjk_count > 0:
        # Must provide meaningfully more content than the 2-3 sentence summary on the card
        if total_chars < min(360, summary_len + 110):
            return False

    if len(cleaned) < 2 and total_chars < 380:
        return False

    return True


def is_mostly_english(paragraphs: Sequence[str]) -> bool:
    """Return True if the extracted article text is primarily English rather than Chinese."""
    joined = " ".join(paragraphs)
    cjk_count = len(_CJK_RE.findall(joined))
    alpha_count = len(_ASCII_ALPHA_RE.findall(joined))
    if alpha_count < 180:
        return False
    return cjk_count < 45 or alpha_count > cjk_count * 4


def extract_paragraphs_from_html(raw_html: str, *, url: str | None = None) -> list[str]:
    """Extract clean article body paragraphs from raw webpage HTML using trafilatura + BS4 fallback."""
    if not raw_html or not raw_html.strip():
        return []

    extracted_paras: list[str] = []
    try:
        traf_text = trafilatura.extract(
            raw_html,
            url=url,
            include_comments=False,
            include_tables=False,
            favor_recall=True,
        )
        if traf_text and traf_text.strip():
            extracted_paras = clean_paragraphs(traf_text.splitlines())
    except Exception as exc:
        logger.debug("Trafilatura extraction error for %s: %s", url, exc)

    if is_valid_full_text(extracted_paras):
        return extracted_paras

    # Fallback: targeted <article> / <main> paragraph extraction via BeautifulSoup
    try:
        soup = BeautifulSoup(raw_html, "html.parser")
        for noisy in soup(["script", "style", "noscript", "svg", "iframe", "nav", "footer", "header", "aside", "form"]):
            noisy.decompose()
        container = (
            soup.find("article")
            or soup.find("main")
            or soup.find(attrs={"class": re.compile(r"(article|post|entry|content|story|detail)", re.I)})
            or soup.body
        )
        if container is not None:
            p_texts = [
                re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                for p in container.find_all(["p", "h2", "h3", "blockquote"])
            ]
            bs_paras = clean_paragraphs([t for t in p_texts if len(t) >= 18])
            if sum(len(x) for x in bs_paras) > sum(len(x) for x in extracted_paras):
                return bs_paras
    except Exception as exc:
        logger.debug("BeautifulSoup fallback extraction error for %s: %s", url, exc)

    return extracted_paras


async def fetch_webpage_paragraphs(
    url: str,
    client: httpx.AsyncClient,
    *,
    timeout_seconds: float = 12.0,
) -> tuple[str, list[str]]:
    """Fetch a webpage and return (final_resolved_url, extracted_paragraphs)."""
    parsed = urlsplit((url or "").strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return url, []

    try:
        response = await client.get(url, headers=_BROWSER_HEADERS, timeout=timeout_seconds)
        if response.status_code >= 400:
            logger.debug("Full-text HTTP %d for %s", response.status_code, url)
            return url, []
        content_type = (response.headers.get("content-type") or "").lower()
        if content_type and not any(t in content_type for t in ("html", "xml", "text/plain")):
            return str(response.url), []
        final_url = str(response.url) if str(response.url).startswith(("http://", "https://")) else url
        html_text = response.text
        paras = await asyncio.to_thread(extract_paragraphs_from_html, html_text, url=final_url)
        return final_url, paras
    except Exception as exc:
        logger.debug("Full-text fetch failed for %s: %s", url, exc)
        return url, []


def _strip_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    match = _JSON_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


async def _translate_chunk_gemini(
    entries: list[dict[str, Any]],
    *,
    api_key: str,
    model: str,
    timeout_seconds: float,
    genai_client: Any | None = None,
) -> dict[int, list[str]]:
    system_prompt = (
        "你是一位资深科技与国际新闻中文编译主编。请将输入的英文新闻正文完整、准确、自然流畅地编译为简体中文正文段落。\n"
        "要求：\n"
        "1. 忠实还原原文全部核心事实、细节数据、人物引述、技术背景与行业脉络，严禁缩水成短短几句摘要，也严禁编造原文没有的事实。\n"
        "2. 保持清晰的自然段划分（`paragraphs` 字符串数组，每段 1~4 句，适合手机端舒适阅读），专有名词首次出现可保留英文括注（如 AI Agent、OpenAI）。\n"
        "3. 自动剔除原文末尾可能混入的订阅推销、广告导流或无关版权套话。\n"
        "4. 严格按给定的 JSON Schema 输出 `articles` 列表，并保持每个 `item_id` 原样对应。"
    )
    user_prompt = json.dumps(entries, ensure_ascii=False, indent=2)

    owns_client = genai_client is None
    client = (
        genai_client
        if genai_client is not None
        else genai.Client(
            api_key=api_key,
            http_options={"timeout": int(timeout_seconds * 1000)},
        )
    )
    try:
        interaction = await client.aio.interactions.create(
            model=model,
            system_instruction=system_prompt,
            input=user_prompt,
            generation_config={"temperature": 0.2},
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": TranslatedBatchPayload.model_json_schema(),
            },
            store=False,
        )
    finally:
        if owns_client and hasattr(client, "aio") and hasattr(client.aio, "aclose"):
            await client.aio.aclose()

    if getattr(interaction, "status", None) != "completed":
        raise RuntimeError(f"Gemini translation status={getattr(interaction, 'status', None)!r}")

    raw_out = _strip_fences(getattr(interaction, "output_text", "") or "")
    parsed = TranslatedBatchPayload.model_validate_json(raw_out)
    return {entry.item_id: clean_paragraphs(entry.paragraphs) for entry in parsed.articles}


async def _translate_chunk_openai(
    entries: list[dict[str, Any]],
    *,
    api_key: str,
    base_url: str,
    model: str,
    timeout_seconds: float,
    http_client: httpx.AsyncClient | None = None,
) -> dict[int, list[str]]:
    schema_json = json.dumps(TranslatedBatchPayload.model_json_schema(), ensure_ascii=False)
    system_prompt = (
        "请将输入的英文新闻正文完整、准确、流畅地编译为简体中文多段落正文（严禁浓缩为短摘要，剔除广告订阅套话）。\n"
        f"必须严格输出匹配以下 JSON Schema 的 JSON 对象：\n{schema_json}"
    )
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(entries, ensure_ascii=False)},
        ],
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    endpoint = f"{base_url.rstrip('/')}/chat/completions"

    owns_client = http_client is None
    client = http_client if http_client is not None else httpx.AsyncClient(timeout=timeout_seconds)
    try:
        resp = await client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        body = resp.json()
    finally:
        if owns_client:
            await client.aclose()

    content = body["choices"][0]["message"]["content"]
    parsed = TranslatedBatchPayload.model_validate_json(_strip_fences(content))
    return {entry.item_id: clean_paragraphs(entry.paragraphs) for entry in parsed.articles}


async def translate_english_articles(
    english_items: Sequence[tuple[int, CuratedItem, list[str]]],
    app_config: AppConfig,
    secrets: SecretsConfig,
    *,
    genai_client: Any | None = None,
    batch_size: int = 4,
) -> dict[int, list[str]]:
    """Translate extracted English full-text articles into fluent Chinese paragraphs in batches."""
    if not english_items:
        return {}

    chunks: list[list[dict[str, Any]]] = []
    for start in range(0, len(english_items), max(1, batch_size)):
        slice_items = english_items[start : start + max(1, batch_size)]
        chunks.append(
            [
                {
                    "item_id": item_id,
                    "zh_title": item.title,
                    "en_paragraphs": paras[:24],
                }
                for item_id, item, paras in slice_items
            ]
        )

    sem = asyncio.Semaphore(2)
    results: dict[int, list[str]] = {}

    async def _run_chunk(chunk_payload: list[dict[str, Any]]) -> dict[int, list[str]]:
        async with sem:
            ai_cfg = app_config.ai
            if ai_cfg.provider == "gemini" and secrets.gemini_api_key:
                try:
                    return await _translate_chunk_gemini(
                        chunk_payload,
                        api_key=secrets.gemini_api_key,
                        model=ai_cfg.gemini_model,
                        timeout_seconds=max(ai_cfg.timeout_seconds, 90.0),
                        genai_client=genai_client,
                    )
                except ( Exception, ValidationError ) as exc:
                    logger.warning("Gemini full-text translation chunk failed: %s", exc)
                    if secrets.openai_api_key:
                        try:
                            return await _translate_chunk_openai(
                                chunk_payload,
                                api_key=secrets.openai_api_key,
                                base_url=secrets.openai_base_url or ai_cfg.openai_base_url,
                                model=secrets.openai_model or ai_cfg.openai_model,
                                timeout_seconds=max(ai_cfg.timeout_seconds, 90.0),
                            )
                        except Exception as fb_exc:
                            logger.warning("Fallback full-text translation chunk failed: %s", fb_exc)
                    return {}

            if secrets.openai_api_key:
                try:
                    return await _translate_chunk_openai(
                        chunk_payload,
                        api_key=secrets.openai_api_key,
                        base_url=secrets.openai_base_url or ai_cfg.openai_base_url,
                        model=secrets.openai_model or ai_cfg.openai_model,
                        timeout_seconds=max(ai_cfg.timeout_seconds, 90.0),
                    )
                except Exception as exc:
                    logger.warning("OpenAI-compatible full-text translation chunk failed: %s", exc)
            return {}

    chunk_maps = await asyncio.gather(*(_run_chunk(c) for c in chunks))
    for mapping in chunk_maps:
        results.update(mapping)
    return results


def _find_candidate_raw_articles(
    item: CuratedItem,
    raw_articles: Sequence[RawArticle],
    by_norm_url: dict[str, RawArticle],
) -> list[RawArticle]:
    """Return primary matched RawArticle followed by any merged sibling RawArticles."""
    candidates: list[RawArticle] = []
    seen_ids: set[int] = set()

    norm_u = normalize_url(item.url)
    if norm_u and norm_u in by_norm_url:
        primary = by_norm_url[norm_u]
        candidates.append(primary)
        seen_ids.add(id(primary))

    source_set = {s.strip() for s in item.sources if s and s.strip()}
    for raw in raw_articles:
        if id(raw) in seen_ids:
            continue
        if raw.source_name in source_set and title_similarity(raw.title, item.title) >= 0.45:
            candidates.append(raw)
            seen_ids.add(id(raw))
    return candidates


async def enrich_report_with_full_text(
    report: CuratedReport,
    raw_articles: Sequence[RawArticle],
    app_config: AppConfig,
    secrets: SecretsConfig,
    *,
    http_client: httpx.AsyncClient | None = None,
    genai_client: Any | None = None,
    decode_gnews: bool = True,
    max_concurrency: int = 6,
) -> CuratedReport:
    """Enrich selected CuratedReport items with clean full-text paragraphs and EN->ZH translation."""
    all_items: list[CuratedItem] = list(report.ai_tech) + list(report.world_politics)
    if not all_items:
        return report

    by_norm_url: dict[str, RawArticle] = {}
    for raw in raw_articles:
        nu = normalize_url(raw.url)
        if nu and nu not in by_norm_url:
            by_norm_url[nu] = raw

    semaphore = asyncio.Semaphore(max(1, max_concurrency))
    stats = {"rss_hit": 0, "web_hit": 0, "translated": 0, "blocked_or_short": 0}
    extracted_by_idx: dict[int, list[str]] = {}

    async def _enrich_single(idx: int, item: CuratedItem, active_client: httpx.AsyncClient) -> None:
        async with semaphore:
            # 1. Decode Google News redirect wrapper URL if present (stored in resolved_url so item.url stays grounded for dedup)
            target_url = item.url
            if decode_gnews and is_google_news_url(target_url):
                decoded = await decode_google_news_url(target_url)
                if decoded and decoded != target_url:
                    target_url = decoded
                    item.resolved_url = decoded

            # 2. Check full RSS text from primary or merged sibling RawArticle first
            candidates = _find_candidate_raw_articles(item, raw_articles, by_norm_url)
            for raw in candidates:
                if raw.full_rss_text:
                    rss_paras = clean_paragraphs(raw.full_rss_text.split("\n\n"))
                    if is_valid_full_text(rss_paras, summary=item.summary):
                        extracted_by_idx[idx] = rss_paras
                        stats["rss_hit"] += 1
                        return

            # 3. Fetch full webpage HTML from primary URL (and fallback to sibling source URLs if blocked)
            urls_to_try = [target_url]
            for raw in candidates:
                cand_url = raw.url
                if cand_url and cand_url not in urls_to_try:
                    urls_to_try.append(cand_url)

            for attempt_idx, cand_url in enumerate(urls_to_try[:3]):
                effective_url = cand_url
                if decode_gnews and is_google_news_url(effective_url):
                    effective_url = await decode_google_news_url(effective_url)
                    if attempt_idx == 0 and effective_url and effective_url != cand_url:
                        item.resolved_url = effective_url

                resolved_url, web_paras = await fetch_webpage_paragraphs(effective_url, active_client)
                if attempt_idx == 0 and resolved_url and not is_google_news_url(resolved_url) and resolved_url != item.url:
                    item.resolved_url = resolved_url

                if is_valid_full_text(web_paras, summary=item.summary):
                    extracted_by_idx[idx] = web_paras
                    stats["web_hit"] += 1
                    return

            stats["blocked_or_short"] += 1

    if http_client is not None:
        await asyncio.gather(*(_enrich_single(i, it, http_client) for i, it in enumerate(all_items)))
    else:
        async with httpx.AsyncClient(follow_redirects=True, headers=_BROWSER_HEADERS) as internal_client:
            await asyncio.gather(
                *(_enrich_single(i, it, internal_client) for i, it in enumerate(all_items))
            )

    # 4. Batch-translate English full texts into Simplified Chinese
    english_to_translate: list[tuple[int, CuratedItem, list[str]]] = []
    for idx, paras in extracted_by_idx.items():
        item = all_items[idx]
        if is_mostly_english(paras):
            english_to_translate.append((idx, item, paras))
        else:
            item.full_text_paragraphs = paras
            item.original_en_paragraphs = []
            item.is_translated_full_text = False
            item.has_full_text = True

    if english_to_translate:
        translated_map = await translate_english_articles(
            english_to_translate,
            app_config,
            secrets,
            genai_client=genai_client,
        )
        for idx, item, orig_en_paras in english_to_translate:
            zh_paras = translated_map.get(idx) or []
            if is_valid_full_text(zh_paras, summary=item.summary):
                item.full_text_paragraphs = zh_paras
                item.original_en_paragraphs = orig_en_paras
                item.is_translated_full_text = True
                item.has_full_text = True
                stats["translated"] += 1
            else:
                #Per user Choice 1.A: do not show raw untranslated English or fake fallback;
                # if Chinese full-text compilation failed, hide the full-text button cleanly.
                item.full_text_paragraphs = []
                item.original_en_paragraphs = []
                item.is_translated_full_text = False
                item.has_full_text = False
                stats["blocked_or_short"] += 1

    ready_count = sum(1 for it in all_items if it.has_full_text)
    logger.info(
        "Full-text enrichment complete: %d/%d ready (rss=%d, web=%d, en_translated=%d, hidden_paywall_or_short=%d)",
        ready_count,
        len(all_items),
        stats["rss_hit"],
        stats["web_hit"],
        stats["translated"],
        stats["blocked_or_short"],
    )
    return report
