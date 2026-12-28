from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from app.ai_agent import RedditAIAgent
from app.config import Settings
from app.db import Database, DraftRecord

logger = logging.getLogger(__name__)


class BotStates(StatesGroup):
    waiting_subreddit = State()
    waiting_task = State()
    waiting_new_sub = State()
    waiting_product_brief = State()


REWRITE_PRESETS: dict[str, str] = {
    "lively": "Перепиши более живо, разговорно и естественно, как обычный разработчик на Reddit, убери все шаблоны ИИ.",
    "shorter": "Сделай текст короче на 40%, убери воду, оставь только суть и конкретику.",
    "soft": "Убери любое упоминание продукта и ссылок, оставь 100% чистой пользы и личного опыта.",
}


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✍️ Написать пост"), KeyboardButton(text="🔍 Сканировать треды")],
            [KeyboardButton(text="📋 Черновики"), KeyboardButton(text="📌 Сабреддиты")],
            [KeyboardButton(text="📝 О продукте"), KeyboardButton(text="📊 Статус")],
        ],
        resize_keyboard=True,
    )


def draft_keyboard(draft: DraftRecord, *, can_publish_api: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if draft.status == "pending":
        pub_label = (
            "✅ Опубликовать на Reddit"
            if can_publish_api
            else "✅ Опубликовать (нужен Reddit API)"
        )
        rows.append(
            [InlineKeyboardButton(text=pub_label, callback_data=f"pub:{draft.id}")]
        )
        rows.append(
            [
                InlineKeyboardButton(text="🔄 Живее", callback_data=f"rw:{draft.id}:lively"),
                InlineKeyboardButton(text="✂️ Короче", callback_data=f"rw:{draft.id}:shorter"),
                InlineKeyboardButton(text="🕊 Мягче", callback_data=f"rw:{draft.id}:soft"),
            ]
        )
        rows.append(
            [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rej:{draft.id}")]
        )

    link_url = draft.published_url or draft.target_url
    if link_url:
        link_text = (
            "🌐 Открыть опубликованное"
            if draft.published_url
            else (
                "🔗 Открыть тред на Reddit"
                if draft.kind == "comment"
                else f"🔗 Открыть r/{draft.subreddit}"
            )
        )
        rows.append([InlineKeyboardButton(text=link_text, url=link_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def subreddits_keyboard(subs: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for sub in subs:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🗑 Удалить r/{sub}",
                    callback_data=f"sub:del:{sub}",
                )
            ]
        )
    rows.append(
        [InlineKeyboardButton(text="➕ Добавить сабреддит", callback_data="sub:add")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_draft_text(draft: DraftRecord) -> str:
    kind_label = "📝 Пост на Reddit" if draft.kind == "post" else "💬 Комментарий на Reddit"
    status_badge = {
        "pending": "⏳ Ожидает одобрения",
        "published": "✅ Опубликовано",
        "rejected": "🗑 Отклонено",
    }.get(draft.status, draft.status)

    lines = [
        f"<b>{kind_label} #{draft.id}</b> — <code>r/{html.escape(draft.subreddit)}</code>",
        f"Статус: <b>{status_badge}</b>",
    ]
    if draft.kind == "comment" and draft.target_title:
        lines.append(f"🎯 <b>Тред:</b> {html.escape(draft.target_title[:160])}")
    if draft.kind == "post":
        lines.append(f"\n<b>Заголовок:</b>\n<code>{html.escape(draft.title)}</code>")

    body_preview = draft.body
    if len(body_preview) > 2800:
        body_preview = body_preview[:2797].rstrip() + "..."
    lines.append(f"\n<b>Текст:</b>\n{html.escape(body_preview)}")

    if draft.rules_note:
        lines.append(f"\n⚠️ <i>Проверка правил: {html.escape(draft.rules_note)}</i>")

    return "\n".join(lines)


def build_router(
    *,
    db: Database,
    settings: Settings,
    agent: RedditAIAgent,
) -> Router:
    router = Router()

    def _is_allowed(user_id: int | None) -> bool:
        if not settings.allowed_user_ids:
            return True
        return user_id is not None and user_id in settings.allowed_user_ids

    async def _deny_if_unauthorized(target: Message | CallbackQuery) -> bool:
        uid = target.from_user.id if target.from_user else None
        if _is_allowed(uid):
            return False
        if isinstance(target, Message):
            await target.answer("🔒 Это приватный Reddit ИИ-ассистент. Доступ ограничен.")
        else:
            await target.answer("🔒 Доступ ограничен", show_alert=True)
        return True

    @router.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        await message.answer(
            "🤖 <b>Привет! Я твой Reddit ИИ-агент.</b>\n\n"
            "Что я умею:\n"
            "• <b>✍️ Написать пост</b> — даёшь задачу, я читаю правила и топ-посты сабреддита и готовлю живой пост.\n"
            "• <b>🔍 Сканировать треды</b> — ищу свежие вопросы твоей аудитории и пишу полезные ответы.\n"
            "• <b>✅ Публикация в 1 клик</b> — ничего не отправляется на Reddit без твоего одобрения (плюс встроен антибан-лимит).\n\n"
            "Быстрая команда: <code>/post SideProject Опиши задачу...</code>",
            reply_markup=main_keyboard(),
        )

    @router.message(Command("post"))
    async def cmd_post(message: Message, command: CommandObject, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        raw = (command.args or "").strip()
        parts = raw.split(maxsplit=1)
        if len(parts) < 2:
            await message.answer(
                "Использование:\n"
                "<code>/post SideProject Расскажи честно как я за выходные сделал Python-бота для поиска фриланс-заказов</code>"
            )
            return
        subreddit, task = parts[0], parts[1]
        status_msg = await message.answer(
            f"⏳ Читаю правила и свежие посты <code>r/{html.escape(subreddit.removeprefix('r/'))}</code>, пишу черновик..."
        )
        draft = await agent.draft_post_from_task(subreddit, task)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    @router.message(F.text == "✍️ Написать пост")
    async def btn_new_post(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        subs = await db.list_subreddits()
        hint = ", ".join(f"<code>{html.escape(s)}</code>" for s in subs[:6]) or "<code>SideProject</code>"
        await state.set_state(BotStates.waiting_subreddit)
        await message.answer(
            f"📌 В какой сабреддит пишем пост?\n"
            f"Отправь название без пробелов (например: {hint})."
        )

    @router.message(BotStates.waiting_subreddit)
    async def fsm_subreddit(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        sub = (message.text or "").strip().removeprefix("r/").removeprefix("/r/").strip("/")
        if not sub or " " in sub:
            await message.answer("Введите название сабреддита одним словом, например: <code>SideProject</code>")
            return
        await state.update_data(subreddit=sub)
        await state.set_state(BotStates.waiting_task)
        await message.answer(
            f"✍️ Опиши задачу для поста в <code>r/{html.escape(sub)}</code> (можно по-русски — "
            "агент сам переведёт и подстроит под стиль сабреддита).\n\n"
            "Например: <i>Поделись опытом, как я сделал Telegram-бота на Python для фильтрации "
            "фриланс-заказов, и спроси у людей, где они ищут клиентов</i>."
        )

    @router.message(BotStates.waiting_task)
    async def fsm_task(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        task = (message.text or "").strip()
        if len(task) < 10:
            await message.answer("Опиши задачу чуть подробнее (хотя бы 10 символов).")
            return
        data = await state.get_data()
        sub = str(data.get("subreddit") or "SideProject")
        await state.clear()

        status_msg = await message.answer(
            f"⏳ Изучаю правила <code>r/{html.escape(sub)}</code> и пишу черновик..."
        )
        draft = await agent.draft_post_from_task(sub, task)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    async def _run_scan(message: Message) -> None:
        subs = await db.list_subreddits()
        if not subs:
            await message.answer("Список сабреддитов пуст. Добавьте их через «📌 Сабреддиты».")
            return
        status_msg = await message.answer(
            f"🔍 Сканирую {len(subs)} сабреддит(ов) на свежие релевантные треды..."
        )
        drafts = await agent.scan_subreddits_and_draft(subs, max_drafts=3)
        if not drafts:
            await status_msg.edit_text(
                "Новых подходящих тредов пока не найдено (либо Reddit ограничил анонимные запросы — "
                "при подключённом OAuth в .env сканирование работает стабильнее)."
            )
            return
        await status_msg.edit_text(f"✅ Найдено релевантных тредов: <b>{len(drafts)}</b>")
        for draft in drafts:
            await message.answer(
                render_draft_text(draft),
                reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.message(Command("scan"))
    @router.message(F.text == "🔍 Сканировать треды")
    async def btn_scan(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        await _run_scan(message)

    @router.message(Command("drafts"))
    @router.message(F.text == "📋 Черновики")
    async def btn_drafts(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        drafts = await db.list_pending_drafts(limit=5)
        if not drafts:
            await message.answer("📭 Нет ожидающих черновиков. Нажмите «✍️ Написать пост» или «🔍 Сканировать треды».")
            return
        for draft in drafts:
            await message.answer(
                render_draft_text(draft),
                reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.message(F.text == "📌 Сабреддиты")
    async def btn_subreddits(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        subs = await db.list_subreddits()
        listing = "\n".join(f"• <code>r/{html.escape(s)}</code>" for s in subs) or "список пуст"
        await message.answer(
            f"📌 <b>Отслеживаемые сабреддиты:</b>\n\n{listing}",
            reply_markup=subreddits_keyboard(subs),
        )

    @router.callback_query(F.data == "sub:add")
    async def cb_sub_add(callback: CallbackQuery, state: FSMContext) -> None:
        if await _deny_if_unauthorized(callback):
            return
        await state.set_state(BotStates.waiting_new_sub)
        if callback.message:
            await callback.message.answer(
                "➕ Введите название сабреддита для добавления (например: <code>Upwork</code> или <code>webdev</code>)."
            )
        await callback.answer()

    @router.message(BotStates.waiting_new_sub)
    async def fsm_new_sub(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        raw = (message.text or "").strip().removeprefix("r/").removeprefix("/r/").strip("/")
        if not raw or " " in raw:
            await message.answer("Введите одно название без пробелов, например: <code>webdev</code>")
            return
        added = await db.add_subreddit(raw)
        await state.clear()
        subs = await db.list_subreddits()
        await message.answer(
            f"✅ Сабреддит <code>r/{html.escape(added)}</code> добавлен!",
            reply_markup=subreddits_keyboard(subs),
        )

    @router.callback_query(F.data.startswith("sub:del:"))
    async def cb_sub_del(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        name = callback.data.split(":", 2)[2]
        await db.remove_subreddit(name)
        subs = await db.list_subreddits()
        listing = "\n".join(f"• <code>r/{html.escape(s)}</code>" for s in subs) or "список пуст"
        if callback.message:
            await callback.message.edit_text(
                f"📌 <b>Отслеживаемые сабреддиты:</b>\n\n{listing}",
                reply_markup=subreddits_keyboard(subs),
            )
        await callback.answer(f"r/{name} удалён")

    @router.message(F.text == "📝 О продукте")
    async def btn_product_brief(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        brief = await agent.get_product_brief()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✏️ Изменить описание продукта", callback_data="brief:edit")]
            ]
        )
        await message.answer(
            "📝 <b>Текущее описание продукта для ИИ-агента:</b>\n\n"
            f"<i>{html.escape(brief)}</i>\n\n"
            "Агент использует это описание как контекст при генерации постов и ответов.",
            reply_markup=kb,
        )

    @router.callback_query(F.data == "brief:edit")
    async def cb_edit_brief(callback: CallbackQuery, state: FSMContext) -> None:
        if await _deny_if_unauthorized(callback):
            return
        await state.set_state(BotStates.waiting_product_brief)
        if callback.message:
            await callback.message.answer(
                "✍️ Отправьте новое описание вашего продукта (лучше на английском, "
                "если планируете постить в англоязычные сабреддиты)."
            )
        await callback.answer()

    @router.message(BotStates.waiting_product_brief)
    async def fsm_save_brief(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        text = (message.text or "").strip()
        if len(text) < 10:
            await message.answer("Описание слишком короткое (нужно хотя бы 10 символов).")
            return
        await db.set_kv("product_brief", text)
        await state.clear()
        await message.answer("✅ Описание продукта обновлено!", reply_markup=main_keyboard())

    @router.message(Command("status"))
    @router.message(F.text == "📊 Статус")
    async def btn_status(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        stats = await db.get_stats()
        subs = await db.list_subreddits()
        api_status = (
            f"✅ Подключён (u/{html.escape(settings.reddit_username)})"
            if settings.reddit_publish_enabled
            else "📝 Только черновики (добавьте ключи Reddit в .env)"
        )
        llm_status = (
            f"✅ {settings.llm_provider} / {settings.llm_model}"
            if settings.llm_api_key.strip() and settings.llm_provider != "heuristic"
            else "⚠️ Шаблонный режим (добавьте LLM_API_KEY в .env)"
        )
        scan_status = (
            f"каждые {settings.scan_interval_minutes} мин"
            if settings.scan_interval_minutes > 0
            else "вручную"
        )
        await message.answer(
            "📊 <b>Статус Reddit ИИ-агента</b>\n\n"
            f"• Reddit API: {api_status}\n"
            f"• ИИ-модель: {html.escape(llm_status)}\n"
            f"• Автосканер: <b>{scan_status}</b>\n"
            f"• Сабреддитов: <b>{len(subs)}</b>\n"
            f"• Опубликовано за 24ч: <b>{stats['published_24h']} / {settings.max_publishes_per_day}</b>\n"
            f"• Всего опубликовано: <b>{stats['published_total']}</b>\n"
            f"• Черновиков ждёт: <b>{stats['pending']}</b>\n"
            f"• Просмотрено тредов: <b>{stats['seen_threads']}</b>"
        )

    # === Draft actions ===

    @router.callback_query(F.data.startswith("pub:"))
    async def cb_publish(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        draft_id = int(callback.data.split(":")[1])
        ok, info = await agent.publish_draft(draft_id)
        if not ok:
            await callback.answer(info[:190], show_alert=True)
            return
        updated = await db.get_draft(draft_id)
        if updated and callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )
        await callback.answer("Опубликовано на Reddit!", show_alert=True)

    @router.callback_query(F.data.startswith("rw:"))
    async def cb_rewrite(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        parts = callback.data.split(":")
        draft_id = int(parts[1])
        preset = parts[2]
        instruction = REWRITE_PRESETS.get(preset, REWRITE_PRESETS["lively"])
        await callback.answer("Переписываю...")

        updated = await agent.rewrite_draft(draft_id, instruction)
        if updated is None:
            await callback.answer("Черновик уже нельзя редактировать", show_alert=True)
            return
        if callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.callback_query(F.data.startswith("rej:"))
    async def cb_reject(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        draft_id = int(callback.data.split(":")[1])
        await db.set_draft_status(draft_id, "rejected")
        updated = await db.get_draft(draft_id)
        if updated and callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )
        await callback.answer("Черновик отклонён")

    return router


async def run_background_scanner(
    *,
    bot: Bot,
    settings: Settings,
    agent: RedditAIAgent,
    stop_event: asyncio.Event,
) -> None:
    interval_min = settings.scan_interval_minutes
    if interval_min <= 0 or not settings.allowed_user_ids:
        logger.info("Background scanner disabled (SCAN_INTERVAL_MINUTES=%s).", interval_min)
        return

    logger.info("Background Reddit scanner started (every %d min)", interval_min)
    while not stop_event.is_set():
        try:
            drafts = await agent.scan_subreddits_and_draft(max_drafts=2)
            for draft in drafts:
                text = render_draft_text(draft)
                markup = draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled)
                for uid in settings.allowed_user_ids:
                    try:
                        await bot.send_message(
                            uid,
                            text,
                            reply_markup=markup,
                            disable_web_page_preview=True,
                        )
                    except Exception as exc:
                        logger.warning("Failed delivering draft to user %s: %s", uid, exc)
        except Exception as exc:
            logger.exception("Background scanner error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_min * 60)
        except asyncio.TimeoutError:
            pass
    logger.info("Background Reddit scanner stopped")
