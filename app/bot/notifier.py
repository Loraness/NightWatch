import logging

from aiogram import Bot

from app.bot.formatters import build_incident_keyboard, format_incident_card
from app.config import settings
from app.models import Incident

logger = logging.getLogger("nightwatch.bot.notifier")


async def notify_incident_resolved(incident: Incident) -> bool:
    """Push a resolved incident card to the configured Telegram chat."""
    if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_CHAT_ID:
        logger.debug(
            "Skipping Telegram notification for incident %s: credentials not configured",
            incident.id,
        )
        return False

    bot = Bot(token=settings.TELEGRAM_BOT_TOKEN)
    try:
        await bot.send_message(
            chat_id=settings.TELEGRAM_CHAT_ID,
            text=format_incident_card(incident),
            parse_mode="HTML",
            reply_markup=build_incident_keyboard(
                incident.id,
                incident.request_id,
                is_closed=(incident.status == "CLOSED"),
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to send Telegram notification for incident %s: %s",
            incident.id,
            exc,
        )
        return False
    finally:
        await bot.session.close()
