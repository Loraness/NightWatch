import html
import uuid

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.models import Incident

MAX_TELEGRAM_MESSAGE_LEN = 4000

_CONFIDENCE_LABELS: dict[str, str] = {
    "HIGH": "Высокая",
    "MEDIUM": "Средняя",
    "LOW": "Низкая",
}


def format_incident_card(incident: Incident) -> str:
    status_badge = {
        "QUEUED": "🕒 В очереди",
        "INVESTIGATING": "🔎 Расследуется",
        "RESOLVED": "🧠 Разобрано",
        "CLOSED": "✅ Закрыто",
        "FAILED": "❌ Ошибка",
    }.get(incident.status, html.escape(incident.status))

    lines = [
        f"<b>Инцидент NightWatch</b> [{status_badge}]",
        f"<b>ID:</b> <code>{incident.id}</code>",
        f"<b>Сервис:</b> <code>{html.escape(incident.service_name)}</code>",
        f"<b>Исключение:</b> <code>{html.escape(incident.exception_type)}</code>",
        f"<b>Request ID:</b> <code>{html.escape(incident.request_id or 'N/A')}</code>",
    ]

    report = incident.ai_report
    if isinstance(report, dict):
        summary = html.escape(str(report.get("summary", "")))
        root_cause = html.escape(str(report.get("root_cause", "")))
        raw_confidence = str(report.get("confidence", "UNKNOWN"))
        confidence = html.escape(_CONFIDENCE_LABELS.get(raw_confidence, raw_confidence))
        runbook_ref = report.get("runbook_reference")
        steps = report.get("remediation_steps") or []

        lines.append("")
        lines.append(f"<b>Сводка (уверенность: {confidence}):</b> {summary}")
        lines.append(f"<b>Причина:</b> {root_cause}")
        if runbook_ref:
            lines.append(f"<b>Источник (БЗ):</b> <code>{html.escape(str(runbook_ref))}</code>")
        if steps:
            formatted_steps = "\n".join(
                f"  {idx}. {html.escape(str(step))}"
                for idx, step in enumerate(steps[:5], start=1)
            )
            lines.append(f"<b>Шаги починки:</b>\n{formatted_steps}")
    else:
        lines.append("")
        lines.append(f"<b>Сообщение:</b> {html.escape(incident.error_message[:300])}")

    rendered = "\n".join(lines)
    if len(rendered) > MAX_TELEGRAM_MESSAGE_LEN:
        return rendered[: MAX_TELEGRAM_MESSAGE_LEN - 3] + "..."
    return rendered


def build_incident_keyboard(
    incident_id: uuid.UUID,
    request_id: str | None = None,
    *,
    is_closed: bool = False,
) -> InlineKeyboardMarkup | None:
    builder = InlineKeyboardBuilder()
    if request_id:
        builder.button(text="📋 Логи запроса", callback_data=f"logs:{incident_id}")
    if not is_closed:
        builder.button(text="✅ Закрыть инцидент", callback_data=f"close:{incident_id}")

    buttons = list(builder.buttons)
    if not buttons:
        return None
    builder.adjust(2)
    return builder.as_markup()
