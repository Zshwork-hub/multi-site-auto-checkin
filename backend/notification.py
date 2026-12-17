"""向个人微信发送新版平台的任务结果。"""

from __future__ import annotations

import logging

from backend.core.executor import ExecutionReport
from signers.base import beijing_now, markdown_escape, push_message


LOGGER = logging.getLogger("checkin.platform.notification")
STATUS_LABELS = {"success": "成功", "failed": "失败", "skipped": "跳过", "missed": "错过定时", "interrupted": "运行中断", "partial": "部分完成"}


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


def notify_personal(settings, user_id, task_name, report):
    mode, encrypted = settings.notification(user_id)
    needs_attention = report.status in {"failed", "partial", "interrupted", "missed"}
    if not encrypted or mode == "off" or (mode == "failure" and not needs_attention):
        return None
    status = STATUS_LABELS.get(report.status, report.status)
    content = "打开签到台查看原因和处理方式。" if needs_attention else "打开签到台查看结果。"
    pushed, _ = push_message(content, title=f"{task_name} · {status}", token=settings.notification_token(encrypted))
    if not pushed:
        LOGGER.warning("PushPlus 未接受本次个人通知")
    return "accepted" if pushed else "failed"
