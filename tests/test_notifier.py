"""Unit tests for src/notifier.py."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from src.config_loader import ConfigError, SecretsConfig, WeChatConfig
from src.curator import CuratedItem, CuratedReport, WeChatCardFields
from src.notifier import (
    WeChatAPIError,
    build_template_payload,
    fetch_access_token,
    send_alert,
    send_daily_report,
    send_template_message,
    truncate_wechat_field,
)


def _sample_report(
    tech_top: str = "OpenAI发布新一代推理模型",
    world_top: str = "美联储宣布维持基准利率不变",
) -> CuratedReport:
    return CuratedReport(
        date_str="2026-12-28",
        highlights=["导读要点一", "导读要点二"],
        ai_tech=[
            CuratedItem(
                title="OpenAI发布新一代推理模型",
                summary="第一句事实。第二句影响。",
                category="ai_tech",
                sources=["OpenAI News"],
                url="https://openai.com/news/model",
            )
        ],
        world_politics=[
            CuratedItem(
                title="美联储宣布维持基准利率不变",
                summary="第一句事实。第二句影响。",
                category="world_politics",
                sources=["BBC World"],
                url="https://bbc.co.uk/news/fed",
            )
        ],
        card=WeChatCardFields(
            date="12月28日 周一",
            tech_top=tech_top,
            world_top=world_top,
            summary="共15条精选·约4分钟读完",
        ),
        reading_minutes=4,
        generated_at="2026-12-28T08:40:00+08:00",
    )


def _sample_secrets(alert_template_id: str | None = None) -> SecretsConfig:
    return SecretsConfig(
        wechat_app_id="wx_test_appid",
        wechat_app_secret="wx_test_secret",
        wechat_openid="openid_123",
        wechat_template_id="tmpl_daily_001",
        wechat_alert_template_id=alert_template_id,
    )


def test_truncate_wechat_field_respects_limit_and_whitespace() -> None:
    assert truncate_wechat_field("  你好   世界  ", 18) == "你好 世界"
    exact_18 = "一二三四五六七八九十一二三四五六七八"
    assert len(exact_18) == 18
    assert truncate_wechat_field(exact_18, 18) == exact_18

    long_text = "这是一个非常非常长的中文科技新闻标题，需要被截断处理"
    truncated = truncate_wechat_field(long_text, 18)
    assert len(truncated) <= 18
    assert truncated.endswith("…")

    punct_text = "人工智能大模型行业迎来重大突破，随后发布新版本"
    truncated_punct = truncate_wechat_field(punct_text, 18)
    assert len(truncated_punct) <= 18
    assert not truncated_punct.endswith("，…")

    assert truncate_wechat_field("测试", 1) == "测"
    assert truncate_wechat_field("测试", 0) == ""


def test_build_template_payload_truncates_all_fields() -> None:
    fields = WeChatCardFields(
        date="2026年12月28日 星期一 早报特刊提醒",
        tech_top="OpenAI发布全新一代多模态推理模型并开放企业级API接口",
        world_top="二十国集团峰会闭幕并发表关于全球供应链稳定的联合声明",
        summary="今日共精选18条重要资讯，预计完整阅读大约需要5分钟",
    )
    payload = build_template_payload(
        openid="user_openid",
        template_id="tmpl_001",
        url="https://user.github.io/daily/reports/2026-12-28.html",
        fields=fields,
        max_chars=18,
    )

    assert payload["touser"] == "user_openid"
    assert payload["template_id"] == "tmpl_001"
    assert payload["url"] == "https://user.github.io/daily/reports/2026-12-28.html"
    assert set(payload["data"].keys()) == {"date", "tech_top", "world_top", "summary"}
    for field_obj in payload["data"].values():
        assert len(field_obj["value"]) <= 18


@pytest.mark.asyncio
@respx.mock
async def test_fetch_access_token_success_and_error() -> None:
    token_route = respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok_abc", "expires_in": 7200})
    )

    async with httpx.AsyncClient() as client:
        token = await fetch_access_token(client, "appid", "secret")
    assert token == "tok_abc"
    assert token_route.called

    respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"errcode": 40013, "errmsg": "invalid appid"})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(WeChatAPIError) as exc_info:
            await fetch_access_token(client, "bad_appid", "secret")
    assert exc_info.value.errcode == 40013


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_code", [40001, 42001, 40014])
@respx.mock
async def test_send_template_message_retries_once_on_expired_token(retry_code: int) -> None:
    token_route = respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh_token", "expires_in": 7200})
    )
    send_route = respx.post("https://api.weixin.qq.com/cgi-bin/message/template/send").mock(
        side_effect=[
            httpx.Response(200, json={"errcode": retry_code, "errmsg": "invalid credential"}),
            httpx.Response(200, json={"errcode": 0, "errmsg": "ok", "msgid": 123456}),
        ]
    )

    payload = {"touser": "u1", "template_id": "t1", "url": "https://example.com", "data": {}}
    async with httpx.AsyncClient() as client:
        res = await send_template_message(
            client,
            api_base="https://api.weixin.qq.com",
            app_id="appid",
            app_secret="secret",
            payload=payload,
            cached_token="stale_token",
        )

    assert res["errcode"] == 0
    assert res["msgid"] == 123456
    assert token_route.call_count == 1
    assert send_route.call_count == 2
    assert send_route.calls[0].request.url.params["access_token"] == "stale_token"
    assert send_route.calls[1].request.url.params["access_token"] == "fresh_token"


@pytest.mark.asyncio
@respx.mock
async def test_send_template_message_raises_after_retry_exhausted() -> None:
    respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh_token", "expires_in": 7200})
    )
    send_route = respx.post("https://api.weixin.qq.com/cgi-bin/message/template/send").mock(
        side_effect=[
            httpx.Response(200, json={"errcode": 40001, "errmsg": "bad token 1"}),
            httpx.Response(200, json={"errcode": 40001, "errmsg": "bad token 2"}),
        ]
    )

    async with httpx.AsyncClient() as client:
        with pytest.raises(WeChatAPIError) as exc_info:
            await send_template_message(
                client,
                api_base="https://api.weixin.qq.com",
                app_id="appid",
                app_secret="secret",
                payload={"touser": "u1", "template_id": "t1", "url": "", "data": {}},
                cached_token="stale",
            )
    assert exc_info.value.errcode == 40001
    assert send_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_send_daily_report_success_and_missing_secrets() -> None:
    report = _sample_report(
        tech_top="这是一条超过十八个字的超长AI科技新闻头条标题需要自动截断",
    )
    cfg = WeChatConfig()

    with pytest.raises(ConfigError, match="WECHAT_APP_ID"):
        await send_daily_report(
            report,
            "https://example.github.io/reports/2026-12-28.html",
            SecretsConfig(),
            cfg,
        )

    respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok_daily", "expires_in": 7200})
    )
    send_route = respx.post("https://api.weixin.qq.com/cgi-bin/message/template/send").mock(
        return_value=httpx.Response(200, json={"errcode": 0, "errmsg": "ok", "msgid": 99})
    )

    result = await send_daily_report(
        report,
        "https://example.github.io/reports/2026-12-28.html",
        _sample_secrets(),
        cfg,
    )
    assert result["msgid"] == 99
    sent_json = json.loads(send_route.calls[0].request.content.decode("utf-8"))
    assert sent_json["template_id"] == "tmpl_daily_001"
    for item in sent_json["data"].values():
        assert len(item["value"]) <= 18


@pytest.mark.asyncio
@respx.mock
async def test_send_alert_uses_alert_template_and_truncates() -> None:
    respx.get("https://api.weixin.qq.com/cgi-bin/token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok_alert", "expires_in": 7200})
    )
    send_route = respx.post("https://api.weixin.qq.com/cgi-bin/message/template/send").mock(
        return_value=httpx.Response(200, json={"errcode": 0, "errmsg": "ok", "msgid": 77})
    )

    secrets = _sample_secrets(alert_template_id="tmpl_alert_999")
    cfg = WeChatConfig(max_field_chars=18)

    result = await send_alert(
        error_summary="Gemini API timeout after 90 seconds during daily curation",
        date_str="2026-12-28",
        fallback_url="https://github.com/owner/repo/actions/runs/123",
        secrets=secrets,
        wechat_cfg=cfg,
    )
    assert result["msgid"] == 77
    sent_json = json.loads(send_route.calls[0].request.content.decode("utf-8"))
    assert sent_json["template_id"] == "tmpl_alert_999"
    assert sent_json["url"] == "https://github.com/owner/repo/actions/runs/123"
    assert sent_json["data"]["date"]["value"] == "12月28日 异常告警"
    assert sent_json["data"]["tech_top"]["value"] == "早报流水线运行异常"
    assert sent_json["data"]["summary"]["value"] == "请查看Actions日志"
    for item in sent_json["data"].values():
        assert len(item["value"]) <= 18
