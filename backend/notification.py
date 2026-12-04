"""向个人微信发送新版平台的任务结果。"""

from __future__ import annotations

import logging

from backend.core.executor import ExecutionReport
from signers.base import beijing_now, markdown_escape, push_message


LOGGER = logging.getLogger("checkin.platform.notification")
STATUS_LABELS = {"success": "成功", "failed": "失败", "skipped": "跳过"}


def notify_run(report: ExecutionReport) -> None:
    title = "签到任务报告"
    when = beijing_now().strftime("%Y-%m-%d %H:%M:%S")
    status = STATUS_LABELS.get(report.status, report.status)
    lines = [f"## {title}", "", f"{when} · 北京时间", ""]
    lines.append(f"**{markdown_escape(report.task_id)} · {status}**")
    lines.append(markdown_escape(report.message))
    if report.items:
        lines.append("")
        for item in report.items:
            label = STATUS_LABELS.get(item.status, item.status)
            game = markdown_escape(item.game)
            detail = markdown_escape(item.message)
            lines.append(f"- {label} · {game} · {detail}" if game else f"- {label} · {detail}")
    pushed, _ = push_message("\n".join(lines), title=title)
    if not pushed:
        LOGGER.warning("PushPlus 发送失败，请检查本机推送配置")
