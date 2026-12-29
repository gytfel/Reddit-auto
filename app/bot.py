from __future__ import annotations

import asyncio
import html
import logging
import re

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
from app.reddit_client import SUB_FROM_URL_RE, sanitize_subreddit

logger = logging.getLogger(__name__)

URL_IN_TEXT_RE = re.compile(r"https?://(?:www\.|old\.)?reddit\.com/\S+", re.IGNORECASE)


class BotStates(StatesGroup):
    waiting_subreddit = State()
    waiting_task = State()
    waiting_reply_text = State()
    waiting_new_sub = State()
    waiting_rss_url = State()
    waiting_product_brief = State()


REWRITE_PRESETS: dict[str, str] = {
    "lively": "Перепиши более живо, разговорно и естественно, как обычный разработчик на Reddit, убери все шаблоны ИИ.",
    "shorter": "Сделай текст короче на 40%, убери воду, оставь только суть и конкретику.",
    "soft": "Убери любое упоминание продукта и ссылок, оставь 100% чистой пользы и личного опыта.",
    "cta": (
        "Сохрани естественный стиль без ссылок и рекламы, но в самом конце органично добавь "
        "мягкое приглашение вроде 'Still polishing a few things — happy to share the bot if anyone "
        "wants to try it and give feedback', чтобы заинтересованные сами попросили ссылку в комментариях."
    ),
}


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✍️ Написать пост"), KeyboardButton(text="💬 Ответ на пост")],
            [KeyboardButton(text="🔍 Сканировать треды"), KeyboardButton(text="📋 Черновики")],
            [KeyboardButton(text="📌 Сабреддиты и RSS"), KeyboardButton(text="📝 О продукте")],
            [KeyboardButton(text="📊 Статус")],
        ],
        resize_keyboard=True,
    )


def draft_keyboard(draft: DraftRecord, *, can_publish_api: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if draft.status == "pending":
        if can_publish_api:
            rows.append(
                [InlineKeyboardButton(text="✅ Опубликовать на Reddit", callback_data=f"pub:{draft.id}")]
            )
        rows.append(
            [
                InlineKeyboardButton(text="🔄 Живее", callback_data=f"rw:{draft.id}:lively"),
                InlineKeyboardButton(text="✂️ Короче", callback_data=f"rw:{draft.id}:shorter"),
                InlineKeyboardButton(text="🕊 Мягче", callback_data=f"rw:{draft.id}:soft"),
            ]
        )
        if draft.kind == "post":
            rows.append(
                [InlineKeyboardButton(text="🧲 Нативный CTA (запрос в комменты)", callback_data=f"rw:{draft.id}:cta")]
            )
        if not can_publish_api:
            rows.append(
                [
                    InlineKeyboardButton(text="☑️ Опубликовал вручную", callback_data=f"done:{draft.id}"),
                    InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rej:{draft.id}"),
                ]
            )
        else:
            rows.append(
                [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rej:{draft.id}")]
            )

    link_url = draft.published_url or draft.target_url
    if link_url:
        if draft.published_url:
            link_text = "🌐 Открыть опубликованное"
        elif draft.kind == "post":
            link_text = f"🚀 Открыть r/{draft.subreddit} с готовым текстом"
        else:
            link_text = "🔗 Открыть тред на Reddit"
        rows.append([InlineKeyboardButton(text=link_text, url=link_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def subreddits_keyboard(subs: list[str], *, has_rss: bool) -> InlineKeyboardMarkup:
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
    rss_label = "📡 Изменить RSS-ленту Reddit" if has_rss else "📡 Подключить RSS-ленту (prefs/feeds)"
    rows.append([InlineKeyboardButton(text=rss_label, callback_data="rss:set")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_draft_text(draft: DraftRecord) -> str:
    kind_label = "📝 Пост на Reddit" if draft.kind == "post" else "💬 Комментарий на Reddit"
    status_badge = {
        "pending": "⏳ Ожидает публикации",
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
        lines.append(f"\n<b>Заголовок</b> <i>(нажми, чтобы скопировать)</i>:\n<code>{html.escape(draft.title)}</code>")

    body_preview = draft.body
    if len(body_preview) > 2800:
        body_preview = body_preview[:2797].rstrip() + "..."
    lines.append(f"\n<b>Текст</b> <i>(нажми, чтобы скопировать)</i>:\n<pre>{html.escape(body_preview)}</pre>")

    if draft.rules_note:
        lines.append(f"\n⚠️ <i>{html.escape(draft.rules_note)}</i>")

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
            "• <b>✍️ Написать пост</b> — даёшь задачу, я пишу живой пост и даю кнопку, которая открывает Reddit уже с готовым текстом.\n"
            "• <b>💬 Ответ на пост</b> — скидываешь текст любого треда с Reddit, я пишу естественный комментарий.\n"
            "• <b>🔍 Сканировать треды</b> — ищу свежие вопросы в твоей RSS-ленте Reddit.\n"
            "• <b>📝 О продукте</b> — настрой описание своего бота/проекта.\n\n"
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
                "<code>/post SideProject Расскажи честно как я сделал Python-бота</code>"
            )
            return
        subreddit = sanitize_subreddit(parts[0])
        task = parts[1]
        if not subreddit:
            await message.answer("Некорректное название сабреддита. Пример: <code>SideProject</code>")
            return
        status_msg = await message.answer(
            f"⏳ Готовлю пост для <code>r/{html.escape(subreddit)}</code>..."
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
        hint = " • ".join(f"<code>{html.escape(s)}</code>" for s in subs[:6]) or "<code>SideProject</code>"
        await state.set_state(BotStates.waiting_subreddit)
        await message.answer(
            f"📌 В какой сабреддит пишем пост?\n"
            f"Отправь название (например: {hint})."
        )

    @router.message(BotStates.waiting_subreddit)
    async def fsm_subreddit(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        sub = sanitize_subreddit(message.text or "")
        if not sub:
            await message.answer("Введите название сабреддита латиницей, например: <code>SideProject</code>")
            return
        await state.update_data(subreddit=sub)
        await state.set_state(BotStates.waiting_task)
        await message.answer(
            f"✍️ Опиши задачу для поста в <code>r/{html.escape(sub)}</code> (можно по-русски — "
            "агент сам напишет живой английский пост под стиль сабреддита)."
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
            f"⏳ Генерирую пост для <code>r/{html.escape(sub)}</code>..."
        )
        draft = await agent.draft_post_from_task(sub, task)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    # === Manual Reply to Reddit post ===

    @router.message(Command("reply"))
    @router.message(F.text == "💬 Ответ на пост")
    async def btn_reply_post(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.set_state(BotStates.waiting_reply_text)
        await message.answer(
            "💬 <b>Пришли текст поста с Reddit</b>, на который хочешь ответить "
            "(можно вместе со ссылкой на тред — я сам определю сабреддит и добавлю кнопку перехода).\n\n"
            "ИИ напишет естественный, полезный комментарий без навязчивой рекламы."
        )

    @router.message(BotStates.waiting_reply_text)
    async def fsm_reply_text(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        raw = (message.text or "").strip()
        if len(raw) < 15:
            await message.answer("Пришли хотя бы пару предложений из поста Reddit (от 15 символов).")
            return
        await state.clear()

        url_match = URL_IN_TEXT_RE.search(raw)
        post_url = url_match.group(0) if url_match else None
        text_without_url = URL_IN_TEXT_RE.sub("", raw).strip()
        if len(text_without_url) < 15:
            await message.answer(
                "⚠️ <b>Нужен сам текст поста/вопроса с Reddit</b>, а не только ссылка "
                "(Reddit блокирует чтение по ссылкам без API-ключа).\n\n"
                "Скопируй заголовок и текст поста с Reddit и отправь сюда (ссылку можно приписать рядом)."
            )
            await state.set_state(BotStates.waiting_reply_text)
            return

        sub = "reddit"
        if post_url:
            sub_match = SUB_FROM_URL_RE.search(post_url)
            if sub_match:
                sub = sub_match.group(1)

        status_msg = await message.answer("⏳ Пишу живой комментарий через ИИ...")
        draft = await agent.draft_reply_to_text(text_without_url, subreddit=sub, post_url=post_url)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    # === Subreddit / RSS Scanner ===

    async def _run_scan(message: Message) -> None:
        subs = await db.list_subreddits()
        rss_url = (await agent.get_rss_url()).strip()
        if not subs and not rss_url:
            await message.answer(
                "Не заданы ни сабреддиты, ни RSS-лента. Нажмите «📌 Сабреддиты и RSS»."
            )
            return
        source_note = "вашей RSS-ленты Reddit" if rss_url else f"{len(subs)} сабреддит(ов)"
        status_msg = await message.answer(f"🔍 Сканирую треды из {source_note}...")
        drafts = await agent.scan_subreddits_and_draft(subs, max_drafts=3)
        if not drafts:
            if not rss_url and not settings.reddit_publish_enabled:
                await status_msg.edit_text(
                    "Новых подходящих тредов не получено (Reddit ограничивает анонимный JSON).\n\n"
                    "💡 <b>Как включить стабильное сканирование без API-ключа:</b>\n"
                    "1. Подпишись на нужные сабреддиты на Reddit.\n"
                    "2. Открой <code>https://www.reddit.com/prefs/feeds/</code> → скопируй ссылку <b>RSS</b> напротив <i>your front page</i>.\n"
                    "3. В боте нажми <b>«📌 Сабреддиты и RSS» → «📡 Подключить RSS-ленту»</b> и вставь ссылку!"
                )
            else:
                await status_msg.edit_text("Новых подходящих тредов пока не найдено — попробуйте чуть позже.")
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
            await message.answer("📭 Нет ожидающих черновиков. Нажмите «✍️ Написать пост» или «💬 Ответ на пост».")
            return
        for draft in drafts:
            await message.answer(
                render_draft_text(draft),
                reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.message(F.text.in_({"📌 Сабреддиты", "📌 Сабреддиты и RSS"}))
    async def btn_subreddits(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        subs = await db.list_subreddits()
        rss_url = (await agent.get_rss_url()).strip()
        listing = "\n".join(f"• <code>r/{html.escape(s)}</code>" for s in subs) or "список пуст"
        rss_line = "✅ Подключена" if rss_url else "❌ Не подключена (взять на reddit.com/prefs/feeds/)"
        await message.answer(
            f"📌 <b>Отслеживаемые сабреддиты:</b>\n{listing}\n\n"
            f"📡 <b>Персональная RSS-лента:</b> {rss_line}",
            reply_markup=subreddits_keyboard(subs, has_rss=bool(rss_url)),
        )

    @router.callback_query(F.data == "sub:add")
    async def cb_sub_add(callback: CallbackQuery, state: FSMContext) -> None:
        if await _deny_if_unauthorized(callback):
            return
        await state.set_state(BotStates.waiting_new_sub)
        if callback.message:
            await callback.message.answer(
                "➕ Введите название сабреддита для добавления (например: <code>TelegramBots</code> или <code>Python</code>)."
            )
        await callback.answer()

    @router.message(BotStates.waiting_new_sub)
    async def fsm_new_sub(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        raw = sanitize_subreddit(message.text or "")
        if not raw:
            await message.answer("Введите название латиницей без пробелов, например: <code>Python</code>")
            return
        added = await db.add_subreddit(raw)
        await state.clear()
        subs = await db.list_subreddits()
        rss_url = (await agent.get_rss_url()).strip()
        await message.answer(
            f"✅ Сабреддит <code>r/{html.escape(added)}</code> добавлен!",
            reply_markup=subreddits_keyboard(subs, has_rss=bool(rss_url)),
        )

    @router.callback_query(F.data.startswith("sub:del:"))
    async def cb_sub_del(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        name = callback.data.split(":", 2)[2]
        await db.remove_subreddit(name)
        subs = await db.list_subreddits()
        rss_url = (await agent.get_rss_url()).strip()
        listing = "\n".join(f"• <code>r/{html.escape(s)}</code>" for s in subs) or "список пуст"
        rss_line = "✅ Подключена" if rss_url else "❌ Не подключена"
        if callback.message:
            await callback.message.edit_text(
                f"📌 <b>Отслеживаемые сабреддиты:</b>\n{listing}\n\n"
                f"📡 <b>Персональная RSS-лента:</b> {rss_line}",
                reply_markup=subreddits_keyboard(subs, has_rss=bool(rss_url)),
            )
        await callback.answer(f"r/{name} удалён")

    @router.callback_query(F.data == "rss:set")
    async def cb_set_rss(callback: CallbackQuery, state: FSMContext) -> None:
        if await _deny_if_unauthorized(callback):
            return
        await state.set_state(BotStates.waiting_rss_url)
        if callback.message:
            await callback.message.answer(
                "📡 <b>Как подключить официальную RSS-ленту Reddit:</b>\n"
                "1. Открой <code>https://www.reddit.com/prefs/feeds/</code>\n"
                "2. В разделе <i>private listings</i> нажми правой кнопкой на <b>RSS</b> напротив <i>your front page</i> → <b>Копировать адрес ссылки</b>.\n"
                "3. Отправь эту ссылку сюда (или отправь <code>clear</code>, чтобы отключить)."
            )
        await callback.answer()

    @router.message(BotStates.waiting_rss_url)
    async def fsm_save_rss(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        raw = (message.text or "").strip()
        await state.clear()
        if raw.lower() == "clear":
            await db.set_kv("reddit_rss_url", "")
            await message.answer("🗑 RSS-лента отключена.", reply_markup=main_keyboard())
            return
        if not raw.startswith("http") or "reddit.com" not in raw:
            await message.answer(
                "Это не похоже на ссылку Reddit RSS (должна начинаться с https://www.reddit.com/...). Попробуйте снова.",
                reply_markup=main_keyboard(),
            )
            return
        await db.set_kv("reddit_rss_url", raw)
        await message.answer(
            "✅ Персональная RSS-лента сохранена! Теперь попробуй нажать <b>«🔍 Сканировать треды»</b>.",
            reply_markup=main_keyboard(),
        )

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
                "✍️ Отправьте новое описание вашего продукта (можно по-русски или по-английски)."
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
        rss_url = (await agent.get_rss_url()).strip()
        api_status = (
            f"✅ OAuth подключён (u/{html.escape(settings.reddit_username)})"
            if settings.reddit_publish_enabled
            else ("📡 RSS-лента подключена (ручная публикация)" if rss_url else "📝 Режим черновиков (ручная публикация)")
        )
        llm_status = (
            f"✅ {settings.llm_provider} / {settings.llm_model}"
            if settings.llm_api_key.strip() and settings.llm_provider in {"gemini", "openai_compatible"}
            else f"⚠️ Шаблонный режим (LLM_PROVIDER={settings.llm_provider}, ключ пуст)"
        )
        scan_status = (
            f"каждые {settings.scan_interval_minutes} мин"
            if settings.scan_interval_minutes > 0
            else "вручную"
        )
        await message.answer(
            "📊 <b>Статус Reddit ИИ-агента</b>\n\n"
            f"• Reddit: {api_status}\n"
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

    @router.callback_query(F.data.startswith("done:"))
    async def cb_mark_manual_done(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        draft_id = int(callback.data.split(":")[1])
        await db.set_draft_status(draft_id, "published")
        updated = await db.get_draft(draft_id)
        if updated and callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )
        await callback.answer("Отмечено как опубликованное!")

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
