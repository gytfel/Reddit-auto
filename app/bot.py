from __future__ import annotations

import asyncio
import html
import logging
import re

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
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
from app.platforms import PLATFORM_BY_CODE, PLATFORMS
from app.reddit_client import SUB_FROM_URL_RE, sanitize_subreddit

logger = logging.getLogger(__name__)

URL_IN_TEXT_RE = re.compile(r"https?://(?:www\.|old\.)?reddit\.com/\S+", re.IGNORECASE)

DAY_EMOJIS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣")


class BotStates(StatesGroup):
    waiting_subreddit = State()
    waiting_task = State()
    waiting_platform_task = State()
    waiting_reply_text = State()
    waiting_new_sub = State()
    waiting_rss_url = State()
    waiting_product_brief = State()


REWRITE_PRESETS: dict[str, str] = {
    "lively": "Перепиши более живо, разговорно и естественно, как живой автор, убери все шаблоны ИИ.",
    "shorter": "Сделай текст короче на 40%, убери воду, оставь только суть и конкретику.",
    "soft": "Убери любое упоминание продукта и ссылок, оставь 100% чистой пользы и личного опыта.",
    "cta": (
        "Сохрани естественный стиль без ссылок и рекламы, но в самом конце органично добавь "
        "мягкое приглашение, чтобы заинтересованные сами попросили ссылку в комментариях."
    ),
    "translate": (
        "Адаптируй и естественно переведи этот черновик на указанный выходной язык, "
        "сохранив формат площадки, смысл и живой стиль без дословного машинного перевода."
    ),
}


def lang_badge(lang: str) -> str:
    return "🇷🇺 RU" if lang == "ru" else "🇬🇧 EN"


def main_keyboard(lang: str = "ru") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✨ Создать контент"), KeyboardButton(text="📅 План на неделю")],
            [KeyboardButton(text="💬 Ответ на пост"), KeyboardButton(text="🔍 Сканировать треды")],
            [KeyboardButton(text="📋 Черновики"), KeyboardButton(text="📝 О продукте")],
            [
                KeyboardButton(text=f"🌐 Язык: {lang_badge(lang)}"),
                KeyboardButton(text="📌 Сабреддиты и RSS"),
                KeyboardButton(text="📊 Статус"),
            ],
        ],
        resize_keyboard=True,
    )


def platform_picker_keyboard(lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for p in PLATFORMS:
        rows.append([InlineKeyboardButton(text=p.label, callback_data=f"plt:{p.code}")])
    ru_label = "✅ 🇷🇺 Русский" if lang == "ru" else "🇷🇺 Русский"
    en_label = "✅ 🇬🇧 English" if lang == "en" else "🇬🇧 English"
    rows.append(
        [
            InlineKeyboardButton(text=ru_label, callback_data="lang:ru"),
            InlineKeyboardButton(text=en_label, callback_data="lang:en"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def weekly_plan_keyboard(items: list[dict[str, str | int]], lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    btn_row: list[InlineKeyboardButton] = []
    for idx, item in enumerate(items[:7]):
        p = PLATFORM_BY_CODE.get(str(item.get("platform", "reels")))
        emoji = p.emoji if p else "✨"
        num = DAY_EMOJIS[idx] if idx < len(DAY_EMOJIS) else f"#{idx + 1}"
        btn_row.append(
            InlineKeyboardButton(text=f"{num} {emoji}", callback_data=f"plan:gen:{idx}")
        )
        if len(btn_row) == 4:
            rows.append(btn_row)
            btn_row = []
    if btn_row:
        rows.append(btn_row)

    other_lang = "en" if lang == "ru" else "ru"
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Другой план", callback_data="plan:regen"),
            InlineKeyboardButton(
                text=f"🌐 План на {lang_badge(other_lang)}",
                callback_data=f"plan:lang:{other_lang}",
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_weekly_plan_text(
    items: list[dict[str, str | int]], lang: str, err_note: str | None = None
) -> str:
    lines = [
        f"📅 <b>Контент-план на 7 дней [{lang_badge(lang)}]</b>\n",
    ]
    for idx, item in enumerate(items[:7]):
        p = PLATFORM_BY_CODE.get(str(item.get("platform", "reels")))
        p_label = p.label if p else str(item.get("platform"))
        sub = str(item.get("subreddit") or "").strip()
        if sub and item.get("platform") == "reddit":
            p_label += f" (r/{sub})"
        num = DAY_EMOJIS[idx] if idx < len(DAY_EMOJIS) else f"{idx + 1}."
        idea = str(item.get("idea") or "")
        lines.append(f"{num} <b>{html.escape(p_label)}</b>\n   {html.escape(idea)}")

    lines.append("\n👇 <i>Нажми на номер дня, чтобы сразу сгенерировать готовый пост / сценарий:</i>")
    if err_note:
        lines.append(f"\n⚠️ <i>{html.escape(err_note)}</i>")
    return "\n".join(lines)


def draft_keyboard(draft: DraftRecord, *, can_publish_api: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    is_reddit = draft.platform == "reddit"

    if draft.status == "pending":
        if is_reddit and can_publish_api:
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
        other_lang = "en" if draft.lang == "ru" else "ru"
        extra_row: list[InlineKeyboardButton] = [
            InlineKeyboardButton(
                text=f"🌐 Перевести на {lang_badge(other_lang)}",
                callback_data=f"rw:{draft.id}:translate:{other_lang}",
            )
        ]
        if is_reddit and draft.kind == "post":
            extra_row.append(
                InlineKeyboardButton(text="🧲 Нативный CTA", callback_data=f"rw:{draft.id}:cta")
            )
        rows.append(extra_row)

        if not (is_reddit and can_publish_api):
            rows.append(
                [
                    InlineKeyboardButton(text="☑️ Опубликовал", callback_data=f"done:{draft.id}"),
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
        elif is_reddit and draft.kind == "post":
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
    spec = PLATFORM_BY_CODE.get(draft.platform)
    if draft.platform == "reddit":
        header_target = f"<code>r/{html.escape(draft.subreddit)}</code>"
        kind_label = "🤖 Пост на Reddit" if draft.kind == "post" else "💬 Комментарий на Reddit"
    else:
        header_target = html.escape(spec.label if spec else draft.platform)
        kind_label = "✨ Контент"

    status_badge = {
        "pending": "⏳ Ожидает публикации",
        "published": "✅ Опубликовано",
        "rejected": "🗑 Отклонено",
    }.get(draft.status, draft.status)

    lines = [
        f"<b>{kind_label} #{draft.id}</b> — {header_target} [{lang_badge(draft.lang)}]",
        f"Статус: <b>{status_badge}</b>",
    ]
    if draft.kind == "comment" and draft.target_title:
        lines.append(f"🎯 <b>Тред:</b> {html.escape(draft.target_title[:160])}")
    if draft.kind == "post" and draft.title:
        lines.append(
            f"\n<b>Заголовок / Хук</b> <i>(нажми, чтобы скопировать)</i>:\n<code>{html.escape(draft.title)}</code>"
        )

    body_preview = draft.body
    if len(body_preview) > 2800:
        body_preview = body_preview[:2797].rstrip() + "..."
    lines.append(
        f"\n<b>Текст</b> <i>(нажми copy, вставляй через Ctrl+Shift+V)</i>:\n<pre>{html.escape(body_preview)}</pre>"
    )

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
            await target.answer("🔒 Это приватный ИИ-маркетолог. Доступ ограничен.")
        else:
            await target.answer("🔒 Доступ ограничен", show_alert=True)
        return True

    async def _safe_edit_text(
        message: Message,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
        disable_web_page_preview: bool = True,
    ) -> None:
        try:
            await message.edit_text(
                text,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise

    @router.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        lang = await agent.get_content_lang()
        await message.answer(
            "🤖 <b>Привет! Я твой ИИ-маркетолог для всех площадок.</b>\n\n"
            "• <b>✨ Создать контент</b> — выбери площадку (Reels/Shorts, Telegram, VC/Habr/Dev.to, X/Threads, Reddit) и получи готовый пост или сценарий.\n"
            "• <b>📅 План на неделю</b> — 7 идей продвижения под твой продукт с генерацией в 1 клик.\n"
            "• <b>🌐 Язык</b> — переключай 🇷🇺 RU / 🇬🇧 EN одной кнопкой в меню (и переводи готовые черновики).\n"
            "• <b>💬 Ответ на пост</b> — живой комментарий на любой тред с Reddit.\n"
            "• <b>📝 О продукте</b> — опиши свой проект один раз, чтобы ИИ знал контекст.",
            reply_markup=main_keyboard(lang),
        )

    # === Language Toggle (RU <-> EN) ===

    @router.message(Command("lang"))
    @router.message(F.text.startswith("🌐 Язык"))
    async def btn_toggle_lang(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        current = await agent.get_content_lang()
        new_lang = await agent.set_content_lang("en" if current == "ru" else "ru")
        desc = (
            "Посты, сценарии Reels/Shorts, статьи (VC/Habr) и контент-план будут на <b>русском языке</b>."
            if new_lang == "ru"
            else "Posts, Reels/Shorts scripts, articles (Dev.to/Reddit/X) and weekly plan will be in <b>English</b>."
        )
        await message.answer(
            f"🌐 Язык генерации переключён на <b>{lang_badge(new_lang)}</b>.\n{desc}",
            reply_markup=main_keyboard(new_lang),
        )

    @router.callback_query(F.data.startswith("lang:"))
    async def cb_set_lang(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        target = callback.data.split(":", 1)[1]
        current = await agent.get_content_lang()
        new_lang = await agent.set_content_lang(target)
        if callback.message and new_lang != current:
            await _safe_edit_text(
                callback.message,
                f"✨ <b>Для какой площадки делаем контент?</b>\n"
                f"Текущий язык: <b>{lang_badge(new_lang)}</b> <i>(можно переключить кнопками внизу)</i>:",
                reply_markup=platform_picker_keyboard(new_lang),
            )
            await callback.message.answer(
                f"🌐 Выбран язык: <b>{lang_badge(new_lang)}</b>",
                reply_markup=main_keyboard(new_lang),
            )
        await callback.answer(f"Язык: {lang_badge(new_lang)}")

    # === Multi-Platform Content Creator ===

    @router.message(Command("create"))
    @router.message(F.text.in_({"✨ Создать контент", "✍️ Написать пост"}))
    async def btn_create_content(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        lang = await agent.get_content_lang()
        await message.answer(
            f"✨ <b>Для какой площадки делаем контент?</b>\n"
            f"Текущий язык: <b>{lang_badge(lang)}</b> <i>(можно переключить кнопками внизу)</i>:",
            reply_markup=platform_picker_keyboard(lang),
        )

    @router.callback_query(F.data.startswith("plt:"))
    async def cb_pick_platform(callback: CallbackQuery, state: FSMContext) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        code = callback.data.split(":", 1)[1]
        spec = PLATFORM_BY_CODE.get(code)
        if spec is None:
            await callback.answer("Неизвестная площадка", show_alert=True)
            return

        lang = await agent.get_content_lang()
        if code == "reddit":
            subs = await db.list_subreddits()
            hint = " • ".join(f"<code>{html.escape(s)}</code>" for s in subs[:6]) or "<code>SideProject</code>"
            await state.set_state(BotStates.waiting_subreddit)
            if callback.message:
                await callback.message.answer(
                    f"📌 <b>Reddit [{lang_badge(lang)}]</b> — в какой сабреддит пишем?\n"
                    f"Отправь название (например: {hint})."
                )
            await callback.answer()
            return

        await state.update_data(platform_code=code)
        await state.set_state(BotStates.waiting_platform_task)
        hint = spec.hint_ru if lang == "ru" else spec.hint_en
        if callback.message:
            await callback.message.answer(
                f"✍️ <b>{html.escape(spec.label)} [{lang_badge(lang)}]</b>\n\n"
                f"Опиши задачу или идею (можно по-русски — итоговый текст будет на <b>{lang_badge(lang)}</b>).\n"
                f"<i>{html.escape(hint)}</i>"
            )
        await callback.answer()

    # === Weekly Plan ===

    async def _send_weekly_plan(target: Message, *, lang: str) -> None:
        status_msg = await target.answer(
            f"📅 Составляю контент-план на 7 дней [{lang_badge(lang)}] под твой продукт..."
        )
        items, err = await agent.generate_weekly_plan(lang=lang)
        await _safe_edit_text(
            status_msg,
            render_weekly_plan_text(items, lang, err_note=err),
            reply_markup=weekly_plan_keyboard(items, lang),
        )

    @router.message(Command("plan"))
    @router.message(F.text == "📅 План на неделю")
    async def btn_weekly_plan(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        lang = await agent.get_content_lang()
        await _send_weekly_plan(message, lang=lang)

    @router.callback_query(F.data == "plan:regen")
    async def cb_plan_regen(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        await callback.answer("Обновляю план...")
        lang = await agent.get_content_lang()
        if callback.message:
            await _send_weekly_plan(callback.message, lang=lang)

    @router.callback_query(F.data.startswith("plan:lang:"))
    async def cb_plan_lang(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        target_lang = callback.data.split(":")[2]
        new_lang = await agent.set_content_lang(target_lang)
        await callback.answer(f"План на {lang_badge(new_lang)}...")
        if callback.message:
            await callback.message.answer(
                f"🌐 Язык генерации переключён на <b>{lang_badge(new_lang)}</b>.",
                reply_markup=main_keyboard(new_lang),
            )
            await _send_weekly_plan(callback.message, lang=new_lang)

    @router.callback_query(F.data.startswith("plan:gen:"))
    async def cb_plan_generate_day(callback: CallbackQuery) -> None:
        if await _deny_if_unauthorized(callback):
            return
        assert callback.data is not None
        idx_str = callback.data.split(":")[2]
        if not idx_str.isdigit():
            await callback.answer("Неверный индекс", show_alert=True)
            return
        idx = int(idx_str)
        items = await agent.get_saved_weekly_plan()
        if idx < 0 or idx >= len(items):
            await callback.answer("План устарел — нажмите «📅 План на неделю» снова.", show_alert=True)
            return

        item = items[idx]
        p_code = str(item.get("platform") or "reels")
        sub = str(item.get("subreddit") or "SideProject") or "SideProject"
        idea = str(item.get("idea") or "")
        lang = await agent.get_content_lang()
        spec = PLATFORM_BY_CODE.get(p_code)
        label = spec.label if spec else p_code

        await callback.answer(f"Генерирую день {idx + 1}...")
        if callback.message:
            status_msg = await callback.message.answer(
                f"⏳ Пишу <b>{html.escape(label)}</b> [{lang_badge(lang)}] по идее дня {idx + 1}..."
            )
            draft = await agent.draft_platform_content(p_code, idea, subreddit=sub, lang=lang)
            await _safe_edit_text(
                status_msg,
                render_draft_text(draft),
                reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            )

    # === Reddit Direct Post Shortcut ===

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
        lang = await agent.get_content_lang()
        status_msg = await message.answer(
            f"⏳ Готовлю пост для <code>r/{html.escape(subreddit)}</code> [{lang_badge(lang)}]..."
        )
        draft = await agent.draft_post_from_task(subreddit, task, lang=lang)
        await _safe_edit_text(
            status_msg,
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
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
            "ИИ напишет естественный, полезный комментарий строго по теме треда."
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
            await message.answer("📭 Нет ожидающих черновиков. Нажмите «✨ Создать контент» или «📅 План на неделю».")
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
            await _safe_edit_text(
                callback.message,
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
                "2. В разделе <i>private listings</i> скопируй ссылку <b>RSS</b> напротив <i>your front page</i>.\n"
                "3. Отправь эту ссылку сюда (или отправь <code>clear</code>, чтобы отключить)."
            )
        await callback.answer()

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
            "📝 <b>Текущее описание продукта для ИИ-маркетолога:</b>\n\n"
            f"<i>{html.escape(brief)}</i>\n\n"
            "Агент использует это описание для плана на неделю и генерации постов.",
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

    @router.message(Command("status"))
    @router.message(F.text == "📊 Статус")
    async def btn_status(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            return
        await state.clear()
        stats = await db.get_stats()
        subs = await db.list_subreddits()
        rss_url = (await agent.get_rss_url()).strip()
        lang = await agent.get_content_lang()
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
            "📊 <b>Статус ИИ-маркетолога</b>\n\n"
            f"• Язык генерации: <b>{lang_badge(lang)}</b>\n"
            f"• Площадки: <b>Reels/Shorts, Telegram, VC/Habr/Dev.to, X/Threads, Reddit</b>\n"
            f"• ИИ-модель: {html.escape(llm_status)}\n"
            f"• Reddit: {api_status}\n"
            f"• Автосканер Reddit: <b>{scan_status}</b>\n"
            f"• Сабреддитов: <b>{len(subs)}</b>\n"
            f"• Опубликовано за 24ч: <b>{stats['published_24h']} / {settings.max_publishes_per_day}</b>\n"
            f"• Всего опубликовано: <b>{stats['published_total']}</b>\n"
            f"• Черновиков ждёт: <b>{stats['pending']}</b>",
            reply_markup=main_keyboard(lang),
        )

    # === FSM Input Handlers (registered AFTER menu buttons so any menu tap cancels input) ===

    @router.message(BotStates.waiting_platform_task)
    async def fsm_platform_task(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        task = (message.text or "").strip()
        if len(task) < 8:
            await message.answer("Опиши задачу чуть подробнее (хотя бы 8 символов).")
            return
        data = await state.get_data()
        code = str(data.get("platform_code") or "reels")
        await state.clear()

        lang = await agent.get_content_lang()
        spec = PLATFORM_BY_CODE.get(code)
        label = spec.label if spec else code
        status_msg = await message.answer(
            f"⏳ Генерирую <b>{html.escape(label)}</b> [{lang_badge(lang)}]..."
        )
        draft = await agent.draft_platform_content(code, task, lang=lang)
        await _safe_edit_text(
            status_msg,
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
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
        lang = await agent.get_content_lang()
        await state.update_data(subreddit=sub)
        await state.set_state(BotStates.waiting_task)
        await message.answer(
            f"✍️ Опиши задачу для поста в <code>r/{html.escape(sub)}</code> "
            f"(итоговый текст будет на <b>{lang_badge(lang)}</b>)."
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

        lang = await agent.get_content_lang()
        status_msg = await message.answer(
            f"⏳ Генерирую пост для <code>r/{html.escape(sub)}</code> [{lang_badge(lang)}]..."
        )
        draft = await agent.draft_post_from_task(sub, task, lang=lang)
        await _safe_edit_text(
            status_msg,
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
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
        await _safe_edit_text(
            status_msg,
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
        )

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

    @router.message(BotStates.waiting_rss_url)
    async def fsm_save_rss(message: Message, state: FSMContext) -> None:
        if await _deny_if_unauthorized(message):
            await state.clear()
            return
        raw = (message.text or "").strip()
        await state.clear()
        lang = await agent.get_content_lang()
        if raw.lower() == "clear":
            await db.set_kv("reddit_rss_url", "")
            await message.answer("🗑 RSS-лента отключена.", reply_markup=main_keyboard(lang))
            return
        if not raw.startswith("http") or "reddit.com" not in raw:
            await message.answer(
                "Это не похоже на ссылку Reddit RSS (должна начинаться с https://www.reddit.com/...). Попробуйте снова.",
                reply_markup=main_keyboard(lang),
            )
            return
        await db.set_kv("reddit_rss_url", raw)
        await message.answer(
            "✅ Персональная RSS-лента сохранена! Теперь попробуй нажать <b>«🔍 Сканировать треды»</b>.",
            reply_markup=main_keyboard(lang),
        )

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
        lang = await agent.get_content_lang()
        await message.answer("✅ Описание продукта обновлено!", reply_markup=main_keyboard(lang))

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
            await _safe_edit_text(
                callback.message,
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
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
            await _safe_edit_text(
                callback.message,
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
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
        target_lang = parts[3] if len(parts) > 3 else None

        existing = await db.get_draft(draft_id)
        if existing is None or existing.status != "pending":
            await callback.answer("Черновик уже нельзя редактировать", show_alert=True)
            return

        instruction = REWRITE_PRESETS.get(preset, REWRITE_PRESETS["lively"])
        await callback.answer("Перевожу..." if preset == "translate" else "Переписываю...")

        updated = await agent.rewrite_draft(draft_id, instruction, target_lang=target_lang)
        if updated and callback.message:
            await _safe_edit_text(
                callback.message,
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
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
            await _safe_edit_text(
                callback.message,
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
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
