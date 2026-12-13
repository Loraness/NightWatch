import html
import uuid

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select

from app.api.chaos import CHAOS_SCENARIOS, trigger_chaos_scenario
from app.bot.formatters import build_incident_keyboard, format_incident_card
from app.config import settings
from app.database import async_session_maker
from app.mcp_server.server import get_logs_by_request_id
from app.models import Incident

router = Router(name="nightwatch-bot")


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    await message.answer(
        "<b>NightWatch — ассистент дежурного инженера</b>\n\n"
        "Карточки инцидентов с диагнозом приходят сюда автоматически сразу после расследования воркером.\n\n"
        "<b>Команды:</b>\n"
        "/incidents — активные открытые инциденты\n"
        "/history — история закрытых инцидентов\n"
        "/chaos — запустить тестовый сбой\n\n"
        "Веб-консоль: <code>http://localhost:8000</code>",
        parse_mode="HTML",
    )


@router.message(Command("incidents"))
async def handle_recent_incidents(message: Message) -> None:
    async with async_session_maker() as session:
        stmt = (
            select(Incident)
            .where(Incident.status != "CLOSED")
            .order_by(Incident.created_at.desc())
            .limit(5)
        )
        incidents = (await session.execute(stmt)).scalars().all()

    if not incidents:
        await message.answer("Всё чисто — открытых инцидентов нет.")
        return

    for inc in incidents:
        await message.answer(
            format_incident_card(inc),
            parse_mode="HTML",
            reply_markup=build_incident_keyboard(
                inc.id,
                inc.request_id,
                is_closed=(inc.status == "CLOSED"),
            ),
        )


@router.message(Command("history"))
async def handle_incident_history(message: Message) -> None:
    async with async_session_maker() as session:
        stmt = (
            select(Incident)
            .where(Incident.status == "CLOSED")
            .order_by(Incident.created_at.desc())
            .limit(5)
        )
        incidents = (await session.execute(stmt)).scalars().all()

    if not incidents:
        await message.answer("В истории пока нет закрытых инцидентов.")
        return

    for inc in incidents:
        await message.answer(
            format_incident_card(inc),
            parse_mode="HTML",
            reply_markup=build_incident_keyboard(
                inc.id,
                inc.request_id,
                is_closed=True,
            ),
        )


@router.message(Command("chaos"))
async def handle_chaos_menu(message: Message) -> None:
    builder = InlineKeyboardBuilder()
    for key, scenario in CHAOS_SCENARIOS.items():
        builder.button(text=scenario.title, callback_data=f"chaos:{key}")
    builder.adjust(2)
    await message.answer(
        "<b>Симулятор сбоев</b>\nВыберите сценарий сбоя для проверки пайплайна:",
        parse_mode="HTML",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(F.data.startswith("logs:"))
async def handle_show_logs(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        return
    raw_id = callback.data.split(":", maxsplit=1)[1]
    try:
        incident_uuid = uuid.UUID(raw_id)
    except ValueError:
        await callback.answer("Некорректный ID инцидента", show_alert=True)
        return

    async with async_session_maker() as session:
        incident = await session.get(Incident, incident_uuid)

    if incident is None or not incident.request_id:
        await callback.answer("У этого инцидента нет request_id", show_alert=True)
        return

    logs_text = await get_logs_by_request_id(incident.request_id)
    safe_logs = html.escape(logs_text[:3500])
    await callback.message.answer(
        f"<b>Логи для</b> <code>{html.escape(incident.request_id)}</code>:\n<pre>{safe_logs}</pre>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("chaos:"))
async def handle_trigger_chaos(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        return
    scenario_key = callback.data.split(":", maxsplit=1)[1]
    if scenario_key not in CHAOS_SCENARIOS:
        await callback.answer("Неизвестный сценарий сбоя", show_alert=True)
        return

    req_id = f"tg-{uuid.uuid4().hex[:12]}"

    redis_pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    try:
        async with async_session_maker() as session:
            result = await trigger_chaos_scenario(scenario_key, req_id, session, redis_pool)
    finally:
        await redis_pool.aclose()

    note = (
        "Задача поставлена в очередь ARQ — отчёт придёт сюда автоматически."
        if result.status == "queued"
        else "Дубликат отсечён в 5-минутном окне Redis."
    )
    await callback.message.answer(
        f"<b>Сценарий:</b> <code>{html.escape(scenario_key)}</code>\n"
        f"<b>Статус:</b> <code>{html.escape(result.status)}</code>\n"
        f"<b>Request ID:</b> <code>{html.escape(req_id)}</code>\n"
        f"{note}",
        parse_mode="HTML",
    )
    await callback.answer("Сценарий отправлен!")


@router.callback_query(F.data.startswith("close:"))
async def handle_close_incident(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        return
    raw_id = callback.data.split(":", maxsplit=1)[1]

    try:
        incident_uuid = uuid.UUID(raw_id)
    except ValueError:
        await callback.answer("Некорректный ID инцидента", show_alert=True)
        return

    async with async_session_maker() as session:
        incident = await session.get(Incident, incident_uuid)

        if not incident:
            await callback.answer("Инцидент не найден", show_alert=True)
            return

        incident.status = "CLOSED"
        await session.commit()

    await callback.message.edit_text(
        format_incident_card(incident),
        parse_mode="HTML",
        reply_markup=build_incident_keyboard(incident.id, incident.request_id, is_closed=True),
    )
    await callback.answer("Инцидент закрыт!")
