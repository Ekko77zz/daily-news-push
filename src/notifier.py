"""Official WeChat Test Account template notification client."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

import httpx

from src.config_loader import ConfigError, SecretsConfig, WeChatConfig, validate_runtime_secrets

if TYPE_CHECKING:
    from src.curator import CuratedReport, WeChatCardFields

logger = logging.getLogger(__name__)

_TOKEN_RETRY_ERRCODES = frozenset({40001, 42001, 40014})
_TRIM_PUNCTUATION = "，。、：；,!?;· "


class WeChatAPIError(RuntimeError):
    """Raised when the WeChat Official API returns an error response."""

    def __init__(self, errcode: int, errmsg: str) -> None:
        self.errcode = errcode
        self.errmsg = errmsg
        super().__init__(f"WeChat API error {errcode}: {errmsg}")


def configure_http_logging() -> None:
    """Disable raw HTTP client logs, which can include credential-bearing URLs."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)


async def _request(
    client: httpx.AsyncClient, method: str, endpoint: str, context: str, **kwargs: Any
) -> httpx.Response:
    configure_http_logging()
    try:
        response = await client.request(method, endpoint, **kwargs)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        # Exception messages and request objects can contain the full secret URL.
        raise WeChatAPIError(-1, f"WeChat {context} request failed ({type(exc).__name__})") from None
    logger.info("WeChat %s returned HTTP %d", context, response.status_code)
    return response


def _read_errcode(body: dict[str, Any], default: int) -> int:
    code = body.get("errcode", default)
    # Never include provider-controlled values in diagnostics.
    if type(code) is not int:
        raise WeChatAPIError(-1, "Invalid WeChat API error code")
    return code


def truncate_wechat_field(text: str, max_chars: int = 18) -> str:
    """Normalize whitespace and truncate text to strictly <= max_chars Unicode characters."""
    if max_chars <= 0:
        return ""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars == 1:
        return cleaned[:1]
    prefix = cleaned[: max_chars - 1].rstrip(_TRIM_PUNCTUATION)
    if not prefix:
        return cleaned[: max_chars - 1] + "…"
    return prefix + "…"


def build_template_payload(
    openid: str,
    template_id: str,
    url: str,
    fields: WeChatCardFields,
    max_chars: int = 18,
) -> dict[str, Any]:
    """Construct the official WeChat template message JSON payload."""
    return {
        "touser": openid,
        "template_id": template_id,
        "url": url,
        "data": {
            "date": {"value": truncate_wechat_field(fields.date, max_chars)},
            "tech_top": {"value": truncate_wechat_field(fields.tech_top, max_chars)},
            "world_top": {"value": truncate_wechat_field(fields.world_top, max_chars)},
            "summary": {"value": truncate_wechat_field(fields.summary, max_chars)},
        },
    }


def _parse_json_response(response: httpx.Response, context: str) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        raise WeChatAPIError(
            -1,
            f"Invalid JSON from WeChat {context} (HTTP {response.status_code})",
        ) from None
    if not isinstance(data, dict):
        raise WeChatAPIError(
            -1,
            f"Unexpected payload type from WeChat {context} (HTTP {response.status_code})",
        )
    if response.status_code != 200 and "errcode" not in data:
        raise WeChatAPIError(
            response.status_code,
            f"HTTP {response.status_code} from WeChat {context}",
        )
    return data


async def fetch_access_token(
    client: httpx.AsyncClient,
    app_id: str,
    app_secret: str,
    api_base: str = "https://api.weixin.qq.com",
) -> str:
    """Fetch an access_token from the official WeChat client_credential endpoint."""
    endpoint = f"{api_base.rstrip('/')}/cgi-bin/token"
    response = await _request(
        client, "GET", endpoint, "token endpoint",
        params={
            "grant_type": "client_credential",
            "appid": app_id,
            "secret": app_secret,
        },
    )
    body = _parse_json_response(response, "token endpoint")

    errcode = _read_errcode(body, 0)
    if errcode != 0:
        raise WeChatAPIError(errcode, "Token request rejected")

    token = body.get("access_token")
    if not isinstance(token, str) or not token.strip():
        raise WeChatAPIError(-1, "Missing access_token in WeChat token response")
    return token.strip()


async def _post_template_message(
    client: httpx.AsyncClient,
    *,
    api_base: str,
    access_token: str,
    encoded_body: bytes,
) -> dict[str, Any]:
    endpoint = f"{api_base.rstrip('/')}/cgi-bin/message/template/send"
    response = await _request(
        client, "POST", endpoint, "template send endpoint",
        params={"access_token": access_token},
        content=encoded_body,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    return _parse_json_response(response, "template send endpoint")


async def send_template_message(
    client: httpx.AsyncClient,
    *,
    api_base: str,
    app_id: str,
    app_secret: str,
    payload: dict[str, Any],
    cached_token: str | None = None,
) -> dict[str, Any]:
    """Send a template message, refreshing access_token once on invalid/expired token errors."""
    token = cached_token.strip() if isinstance(cached_token, str) and cached_token.strip() else None
    if token is None:
        token = await fetch_access_token(client, app_id, app_secret, api_base=api_base)

    encoded_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    body = await _post_template_message(
        client,
        api_base=api_base,
        access_token=token,
        encoded_body=encoded_body,
    )

    errcode = _read_errcode(body, -1)
    if errcode in _TOKEN_RETRY_ERRCODES:
        logger.warning(
            "WeChat template send returned errcode=%d; refreshing access token and retrying once",
            errcode,
        )
        fresh_token = await fetch_access_token(client, app_id, app_secret, api_base=api_base)
        body = await _post_template_message(
            client,
            api_base=api_base,
            access_token=fresh_token,
            encoded_body=encoded_body,
        )
        errcode = _read_errcode(body, -1)

    if errcode != 0:
        raise WeChatAPIError(errcode, "Template send rejected")

    return body


async def send_daily_report(
    report: CuratedReport,
    report_url: str,
    secrets: SecretsConfig,
    wechat_cfg: WeChatConfig,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send the daily morning briefing WeChat template card."""
    validate_runtime_secrets(secrets, require_ai=False, require_wechat=True)

    assert secrets.wechat_app_id is not None
    assert secrets.wechat_app_secret is not None
    assert secrets.wechat_openid is not None
    assert secrets.wechat_template_id is not None

    payload = build_template_payload(
        openid=secrets.wechat_openid,
        template_id=secrets.wechat_template_id,
        url=report_url,
        fields=report.card,
        max_chars=wechat_cfg.max_field_chars,
    )

    if client is not None:
        return await send_template_message(
            client,
            api_base=wechat_cfg.api_base,
            app_id=secrets.wechat_app_id,
            app_secret=secrets.wechat_app_secret,
            payload=payload,
        )

    async with httpx.AsyncClient(timeout=wechat_cfg.request_timeout_seconds) as internal_client:
        return await send_template_message(
            internal_client,
            api_base=wechat_cfg.api_base,
            app_id=secrets.wechat_app_id,
            app_secret=secrets.wechat_app_secret,
            payload=payload,
        )


def _format_alert_date_label(date_str: str) -> str:
    try:
        dt = datetime.strptime(date_str.strip(), "%Y-%m-%d")
        return f"{dt.month}月{dt.day}日 异常告警"
    except ValueError:
        cleaned = date_str.strip() or "今日"
        return f"{cleaned} 异常告警"


async def send_alert(
    error_summary: str,
    date_str: str,
    fallback_url: str,
    secrets: SecretsConfig,
    wechat_cfg: WeChatConfig,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Send a pipeline failure alert card via the official WeChat template API."""
    from src.curator import WeChatCardFields

    missing: list[str] = []
    if not secrets.wechat_app_id:
        missing.append("WECHAT_APP_ID")
    if not secrets.wechat_app_secret:
        missing.append("WECHAT_APP_SECRET")
    if not secrets.wechat_openid:
        missing.append("WECHAT_OPENID")
    template_id = secrets.wechat_alert_template_id or secrets.wechat_template_id
    if not template_id:
        missing.append("WECHAT_TEMPLATE_ID")
    if missing:
        raise ConfigError(f"Missing required runtime secrets: {', '.join(missing)}")

    assert secrets.wechat_app_id is not None
    assert secrets.wechat_app_secret is not None
    assert secrets.wechat_openid is not None
    assert template_id is not None

    max_chars = wechat_cfg.max_field_chars
    fields = WeChatCardFields(
        date=truncate_wechat_field(_format_alert_date_label(date_str), max_chars),
        tech_top=truncate_wechat_field("早报流水线运行异常", max_chars),
        world_top=truncate_wechat_field(error_summary.strip() or "未知运行错误", max_chars),
        summary=truncate_wechat_field("请查看Actions日志", max_chars),
    )

    payload = build_template_payload(
        openid=secrets.wechat_openid,
        template_id=template_id,
        url=fallback_url,
        fields=fields,
        max_chars=max_chars,
    )

    if client is not None:
        return await send_template_message(
            client,
            api_base=wechat_cfg.api_base,
            app_id=secrets.wechat_app_id,
            app_secret=secrets.wechat_app_secret,
            payload=payload,
        )

    async with httpx.AsyncClient(timeout=wechat_cfg.request_timeout_seconds) as internal_client:
        return await send_template_message(
            internal_client,
            api_base=wechat_cfg.api_base,
            app_id=secrets.wechat_app_id,
            app_secret=secrets.wechat_app_secret,
            payload=payload,
        )
