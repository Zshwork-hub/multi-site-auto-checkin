"""签到模块共享的请求、脱敏和推送工具。"""

from __future__ import annotations

import html
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import requests


LOGGER = logging.getLogger("checkin")
# 北京自 1991 年后不实行夏令时；固定 UTC+8 可避免 Windows 缺少 IANA tzdata。
BEIJING_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
PUSHPLUS_URL = "https://www.pushplus.plus/send"
DEFAULT_TIMEOUT = 15


@dataclass(frozen=True)
class AccountSecret:
    """一个账号的显示名称和密钥值；value 永远不应写入日志。"""

    name: str
    value: str


def beijing_now() -> datetime:
    """返回北京时间，避免依赖 GitHub Runner 的系统时区。"""

    return datetime.now(BEIJING_TZ)


def safe_message(value: Any, limit: int = 300) -> str:
    """清理远端文本和常见敏感查询参数，避免污染日志与汇总消息。"""

    text = str(value or "未知原因")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(character if character.isprintable() else " " for character in text)
    text = re.sub(r"(?i)(uid=)[^&\s]+", r"\1***", text).strip()
    return text[:limit]


def read_with_retry(request):
    """只重试一次临时读取失败，写入请求由调用方单独处理。"""
    try:
        return request()
    except (requests.Timeout, requests.ConnectionError):
        return request()
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code not in (502, 503, 504):
            raise
        return request()


def push_message(content: str, title: str = "多站签到报告", *, token: str | None = None) -> tuple[bool, str]:
    """通过 PushPlus 推送 Markdown 消息。"""

    token = (os.getenv("PUSHPLUS_TOKEN", "") if token is None else token).strip()
    if not token:
        return False, "未配置 PUSHPLUS_TOKEN"

    payload = {
        "token": token,
        "title": title,
        "content": content,
        "template": "markdown",
    }
    try:
        response = requests.post(PUSHPLUS_URL, json=payload, timeout=DEFAULT_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            return False, "PushPlus 返回了非对象 JSON"
        if data.get("code") == 200:
            return True, safe_message(data.get("msg") or "推送成功")
        return False, safe_message(data.get("msg") or f"PushPlus 返回 code={data.get('code')}")
    except (requests.RequestException, ValueError) as exc:
        return False, safe_message(exc)


def markdown_escape(text: str) -> str:
    """转义来自远端的少量 Markdown/HTML 特殊字符。"""

    return html.escape(text, quote=False).replace("|", "\\|")
