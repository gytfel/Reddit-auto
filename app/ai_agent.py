from __future__ import annotations

import json
import logging
import re

import httpx

from app.config import Settings
from app.db import Database, DraftRecord
from app.platforms import PLATFORM_BY_CODE
from app.reddit_client import (
    RedditClient,
    RedditPost,
    build_prefilled_submit_url,
    sanitize_subreddit,
)

logger = logging.getLogger(__name__)

RELEVANT_THREAD_PATTERNS = (
    "find clients",
    "get clients",
    "freelance",
    "upwork",
    "job board",
    "finding work",
    "get orders",
    "telegram bot",
    "telegram",
    "side project",
    "feedback",
    "roast my",
    "how do you find",
    "looking for tools",
    "where do you find",
    "first clients",
    "python bot",
    "deleted messages",
    "клиент",
    "заказ",
    "фриланс",
)

POST_SYSTEM_PROMPT = """You are a real indie developer writing a short, authentic Reddit post.
STRICT GROUNDING RULES (violating any rule is a failure):
1. ZERO FABRICATION: Do NOT name ANY library (`python-telegram-bot`, `aiogram`, `Telethon`, etc.), database (`SQLite`, `Postgres`, `CSV`), API method (`getChatHistory`, `edited_message`, webhooks, polling), or hosting (`VPS`, `Docker`) UNLESS the user explicitly wrote that exact detail in their task or matching product context. Do NOT invent metrics, counts, or backup schedules.
2. STICK TO WHAT THE USER ACTUALLY SAID: Describe the idea, motivation, user problem, and high-level experience honestly without making up fake technical implementation details.
3. IGNORE UNRELATED CONTEXT: If "Optional product context" talks about a DIFFERENT project than the user's task, ignore "Optional product context" completely and do NOT mix the two projects.
4. NATURAL HUMAN REDDIT STYLE: Write 2–4 short casual paragraphs (100–200 words). No AI template headers ("**Tech stack**", "**Pain points**"), no hype buzzwords. End with 1 genuine question to spark comments.
5. SUBREDDIT RULES: Follow subreddit rules strictly. No links or hard selling if self-promotion is restricted.
6. LANGUAGE: Write STRICTLY in the Requested output language (Russian if Russian is requested, English if English is requested).

Return STRICT JSON with no markdown wrapper:
{
  "title": "<natural, honest Reddit title, max 120 chars>",
  "body": "<concise human Reddit post in clean Markdown with ZERO invented tech details>",
  "rules_note": "<short Russian reminder about subreddit rules, max 180 chars>"
}"""

COMMENT_SYSTEM_PROMPT = """You are a real developer replying to someone on Reddit.
Read the Reddit thread and the subreddit rules carefully.
Decide if you can leave a genuinely helpful, non-spammy comment.
Rules:
1. ZERO FABRICATION: Never invent fake numbers, fake libraries, or fake technical APIs.
2. VALUE FIRST: At least 85% of the comment must directly answer the OP with practical, real advice.
3. NATURAL TONE: Write 2–6 concise sentences like a normal Reddit user — no corporate fluff, no AI clichés ("Great question!", "Here's what worked for me:").
4. PRODUCT MENTION: Mention the developer's product ONLY if it directly fits AND subreddit rules allow it; never drop unsolicited links. If self-promo is forbidden, give pure helpful advice with zero mention.
5. If the thread is irrelevant or replying would feel spammy, set "should_reply": false.

Return STRICT JSON with no markdown wrapper:
{
  "should_reply": true/false,
  "body": "<helpful Reddit comment in Markdown, or empty string if should_reply=false>",
  "rules_note": "<short Russian explanation of why this thread fits & rule check, max 180 chars>"
}"""

MANUAL_REPLY_SYSTEM_PROMPT = """You are a normal human Reddit user replying to a specific Reddit post provided by the user.
Write a natural, on-topic, human-sounding Reddit comment in the same language as the Reddit post (usually English).
Rules:
1. STAY 100% ON-TOPIC: Reply ONLY to what the Reddit post actually asks or discusses.
2. IGNORE UNRELATED PRODUCT CONTEXT: Only consider "Optional product context" if the Reddit post is explicitly about Telegram bots, Python coding, or that exact problem. For general topics (AskReddit, music, everyday life, casual questions), IGNORE the product context completely and NEVER mention bots, code, or webhooks.
3. ZERO FABRICATION & HUMAN TONE: Keep it short (1–4 casual sentences), conversational, and genuine — no AI clichés, no buzzwords, no bullet lists.

Return STRICT JSON with no markdown wrapper:
{
  "body": "<short, natural, on-topic Reddit comment in plain text>",
  "rules_note": "<short Russian note about tone, max 180 chars>"
}"""

REWRITE_SYSTEM_PROMPT = """You rewrite a content draft based on the user's instruction.
Rules:
1. Keep it natural, human, concise, and tailored to its platform.
2. Preserve the EXACT output language requested (Russian if lang=ru, English if lang=en).
3. NEVER invent new facts, numbers, libraries, or API methods that were not in the original draft.

Return STRICT JSON with no markdown wrapper:
{
  "title": "<updated title, or keep original if comment>",
  "body": "<updated text>",
  "rules_note": "<short Russian note about what changed>"
}"""

WEEKLY_PLAN_SYSTEM_PROMPT = """You are a practical indie marketing strategist creating a 7-day organic promotion plan (zero ad budget).
Rules:
1. Base all 7 ideas strictly on the user's product context — NEVER invent fake features, metrics, or user counts.
2. Mix high-converting organic platforms using ONLY these exact platform codes:
   - "reels" (15-30s TikTok / Reels / Shorts screen-recording idea)
   - "telegram" (Telegram channel or native seed post)
   - "article" (VC.ru / Habr if lang=ru, or Dev.to / IndieHackers if lang=en)
   - "x_threads" (X / Threads short build-in-public thread)
   - "reddit" (authentic value-first Reddit post without spam links)
3. Each idea must have a concrete angle/hook, not vague advice like "post about features".
4. Write all titles and angles STRICTLY in the requested output language (Russian if lang=ru, English if lang=en).

Return STRICT JSON with no markdown wrapper:
{
  "items": [
    {
      "day": 1,
      "platform": "reels",
      "subreddit": "",
      "idea": "<concrete, catchy idea/angle up to 160 chars>"
    }
  ]
}"""


def is_relevant_thread(post: RedditPost) -> bool:
    haystack = f"{post.title}\n{post.selftext}".lower()
    if len(haystack.strip()) < 30:
        return False
    return any(pat in haystack for pat in RELEVANT_THREAD_PATTERNS)


def _clean_json_text(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    return json.loads(cleaned)


class RedditAIAgent:
    """AI agent that researches subreddits, writes drafts, and publishes ONLY after user approval."""

    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        reddit_client: RedditClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.reddit = reddit_client or RedditClient(settings)
        self._llm_http = httpx.AsyncClient(timeout=35.0)

    async def close(self) -> None:
        await self.reddit.close()
        await self._llm_http.aclose()

    async def get_product_brief(self) -> str:
        return await self.db.get_kv("product_brief", default=self.settings.product_brief)

    async def get_rss_url(self) -> str:
        return await self.db.get_kv("reddit_rss_url", default=self.settings.reddit_rss_url)

    async def get_content_lang(self) -> str:
        lang = (await self.db.get_kv("content_lang", default="ru")).strip().lower()
        return lang if lang in {"ru", "en"} else "ru"

    async def set_content_lang(self, lang: str) -> str:
        normalized = "en" if lang.strip().lower() == "en" else "ru"
        await self.db.set_kv("content_lang", normalized)
        return normalized

    async def get_saved_weekly_plan(self) -> list[dict[str, str | int]]:
        raw = await self.db.get_kv("weekly_plan_json", default="[]")
        try:
            data = json.loads(raw)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    async def _call_llm_json(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[dict | None, str | None]:
        """Returns (parsed_json, error_note)."""
        provider = self.settings.llm_provider.strip().lower()
        api_key = self.settings.llm_api_key.strip()
        if provider == "heuristic" or not api_key:
            return (
                None,
                "Шаблонный режим (укажите LLM_PROVIDER=gemini и LLM_API_KEY в .env).",
            )

        try:
            if provider == "gemini":
                if api_key.startswith("AQ."):
                    # Vertex AI Express Mode API key (AQ....)
                    url = (
                        f"https://aiplatform.googleapis.com/v1/publishers/google/models/"
                        f"{self.settings.llm_model}:generateContent"
                    )
                    payload = {
                        "systemInstruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"role": "user", "parts": [{"text": user_prompt[:5000]}]}],
                        "generationConfig": {
                            "temperature": 0.4,
                            "responseMimeType": "application/json",
                        },
                    }
                else:
                    # Google AI Studio API key (AIza...)
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{self.settings.llm_model}:generateContent"
                    )
                    payload = {
                        "system_instruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"role": "user", "parts": [{"text": user_prompt[:5000]}]}],
                        "generationConfig": {
                            "temperature": 0.4,
                            "responseMimeType": "application/json",
                        },
                    }
                resp = await self._llm_http.post(url, params={"key": api_key}, json=payload)
                if resp.status_code >= 400:
                    detail = resp.text[:160].replace("\n", " ")
                    logger.warning("Gemini API HTTP %s: %s", resp.status_code, detail)
                    return None, f"Ошибка Gemini API (HTTP {resp.status_code}): проверьте ключ/регион."
                raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return _clean_json_text(raw), None

            if provider == "openai_compatible":
                url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
                resp = await self._llm_http.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.4,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt[:5000]},
                        ],
                    },
                )
                if resp.status_code >= 400:
                    detail = resp.text[:160].replace("\n", " ")
                    logger.warning("OpenAI-compatible HTTP %s: %s", resp.status_code, detail)
                    return None, f"Ошибка LLM API (HTTP {resp.status_code}): проверьте ключ и модель."
                raw = resp.json()["choices"][0]["message"]["content"]
                return _clean_json_text(raw), None

            return None, f"Неизвестный LLM_PROVIDER='{provider}'. Используйте gemini или openai_compatible."
        except Exception as exc:
            logger.warning("LLM call failed (%s); falling back to template", exc)
            return None, f"Сбой запроса к ИИ ({type(exc).__name__}); показан шаблон."

    async def draft_post_from_task(
        self, subreddit: str, task_prompt: str, *, lang: str | None = None
    ) -> DraftRecord:
        sub = sanitize_subreddit(subreddit) or "SideProject"
        out_lang = lang if lang in {"ru", "en"} else await self.get_content_lang()
        lang_instruction = (
            "Russian (write title and body in natural Russian)"
            if out_lang == "ru"
            else "English (write title and body in natural English)"
        )
        rules = await self.reddit.fetch_subreddit_rules(sub)
        hot_posts = await self.reddit.fetch_posts(sub, sort="hot", limit=5)
        brief = await self.get_product_brief()

        rules_block = "\n".join(rules) if rules else "No public rules fetched; avoid direct self-promo links."
        hot_titles = "\n".join(f"- {p.title}" for p in hot_posts) or "N/A"

        user_prompt = (
            f"Target subreddit: r/{sub}\n"
            f"Requested output language: {lang_instruction}\n\n"
            f"Subreddit rules:\n{rules_block}\n\n"
            f"Recent popular post titles in r/{sub} (match this style):\n{hot_titles}\n\n"
            f"User's task (PRIMARY — ONLY use facts stated here):\n{task_prompt}\n\n"
            f"Optional product context (IGNORE COMPLETELY if it describes a different project than the user's task above):\n{brief}\n"
        )

        llm_data, llm_err = await self._call_llm_json(POST_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("title") and llm_data.get("body"):
            title = str(llm_data["title"]).strip()[:200]
            body = str(llm_data["body"]).strip()
            rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
        else:
            title = f"Built a small tool: {task_prompt[:95].strip()}"
            body = (
                f"Hey r/{sub},\n\n"
                f"{task_prompt.strip()}\n\n"
                "Curious how others here solve this — happy to share technical details "
                "or lessons learned if anyone wants to discuss!"
            )
            rules_note = llm_err or "Проверьте правила сабреддита перед публикацией."

        return await self.db.create_draft(
            platform="reddit",
            lang=out_lang,
            kind="post",
            subreddit=sub,
            task_prompt=task_prompt,
            title=title,
            body=body,
            rules_note=rules_note,
            target_url=build_prefilled_submit_url(sub, title, body),
        )

    async def draft_platform_content(
        self,
        platform_code: str,
        task_prompt: str,
        *,
        subreddit: str = "SideProject",
        lang: str | None = None,
    ) -> DraftRecord:
        spec = PLATFORM_BY_CODE.get(platform_code)
        if spec is None or spec.code == "reddit":
            return await self.draft_post_from_task(subreddit, task_prompt, lang=lang)

        out_lang = lang if lang in {"ru", "en"} else await self.get_content_lang()
        lang_name = "Russian (lang=ru)" if out_lang == "ru" else "English (lang=en)"
        brief = await self.get_product_brief()

        user_prompt = (
            f"Platform: {spec.title}\n"
            f"Output language: {lang_name}\n\n"
            f"User's task (PRIMARY — ONLY use facts stated here):\n{task_prompt}\n\n"
            f"Optional product context (use ONLY if it describes the same project as the task):\n{brief}\n"
        )
        llm_data, llm_err = await self._call_llm_json(spec.system_prompt, user_prompt)
        if llm_data and llm_data.get("body"):
            title = str(llm_data.get("title") or task_prompt[:100]).strip()[:200]
            body = str(llm_data["body"]).strip()
            rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
        else:
            title = task_prompt[:100].strip()
            body = task_prompt.strip()
            rules_note = llm_err or "Шаблонный режим (подключите LLM_API_KEY в .env)."

        return await self.db.create_draft(
            platform=spec.code,
            lang=out_lang,
            kind="post",
            subreddit=spec.code,
            task_prompt=task_prompt,
            title=title,
            body=body,
            rules_note=rules_note,
            target_url=None,
        )

    async def generate_weekly_plan(self, *, lang: str | None = None) -> tuple[list[dict[str, str | int]], str | None]:
        out_lang = lang if lang in {"ru", "en"} else await self.get_content_lang()
        lang_name = "Russian (lang=ru)" if out_lang == "ru" else "English (lang=en)"
        brief = await self.get_product_brief()

        user_prompt = (
            f"Output language: {lang_name}\n\n"
            f"Product to promote:\n{brief}\n\n"
            "Generate 7 distinct, high-converting organic content ideas for Days 1..7."
        )
        llm_data, llm_err = await self._call_llm_json(WEEKLY_PLAN_SYSTEM_PROMPT, user_prompt)
        items: list[dict[str, str | int]] = []
        if llm_data and isinstance(llm_data.get("items"), list):
            for idx, raw_item in enumerate(llm_data["items"][:7], start=1):
                if not isinstance(raw_item, dict):
                    continue
                p_code = str(raw_item.get("platform") or "reels").strip().lower()
                if p_code not in PLATFORM_BY_CODE:
                    p_code = "reels"
                idea = str(raw_item.get("idea") or "").strip()
                if not idea:
                    continue
                sub = sanitize_subreddit(str(raw_item.get("subreddit") or "")) or "SideProject"
                items.append(
                    {
                        "day": idx,
                        "platform": p_code,
                        "subreddit": sub if p_code == "reddit" else "",
                        "idea": idea[:220],
                    }
                )

        if not items:
            # Clean deterministic fallback plan if LLM is offline
            if out_lang == "ru":
                items = [
                    {"day": 1, "platform": "reels", "subreddit": "", "idea": "Короткий скринкаст 15 сек: показываем главную боль и как бот решает её в 1 клик."},
                    {"day": 2, "platform": "telegram", "subreddit": "", "idea": "Пост-знакомство: зачем я сделал этого бота и кому он экономит время."},
                    {"day": 3, "platform": "reddit", "subreddit": "SideProject", "idea": "Честная история создания проекта и вопрос сообществу про фичи."},
                    {"day": 4, "platform": "x_threads", "subreddit": "", "idea": "Тред из 4 постов: путь от идеи до первого рабочего прототипа."},
                    {"day": 5, "platform": "reels", "subreddit": "", "idea": "Видео «До / После»: как выглядела задача руками и как работает с ботом."},
                    {"day": 6, "platform": "article", "subreddit": "", "idea": "Разбор-кейс на VC.ru/Habr: как я написал Telegram-бота на Python и что понял."},
                    {"day": 7, "platform": "reels", "subreddit": "", "idea": "Ответ на частый вопрос пользователей + приглашение протестировать бота."},
                ]
            else:
                items = [
                    {"day": 1, "platform": "reels", "subreddit": "", "idea": "15s screen recording showing the exact problem and how the bot solves it instantly."},
                    {"day": 2, "platform": "x_threads", "subreddit": "", "idea": "4-post build-in-public thread: why I built this Telegram bot and what I learned."},
                    {"day": 3, "platform": "reddit", "subreddit": "SideProject", "idea": "Honest story of building the bot and asking the community for UX feedback."},
                    {"day": 4, "platform": "telegram", "subreddit": "", "idea": "Short channel launch post explaining the 3 core things the bot handles."},
                    {"day": 5, "platform": "reels", "subreddit": "", "idea": "Before vs After demo video showing the manual pain vs the bot workflow."},
                    {"day": 6, "platform": "article", "subreddit": "", "idea": "Dev.to / IndieHackers write-up on shipping a focused Telegram utility in Python."},
                    {"day": 7, "platform": "reels", "subreddit": "", "idea": "Quick FAQ / hidden trick demo inviting viewers to test and drop feedback."},
                ]

        await self.db.set_kv("weekly_plan_json", json.dumps(items, ensure_ascii=False))
        return items, llm_err

    async def draft_reply_to_text(
        self, post_text: str, *, subreddit: str = "reddit", post_url: str | None = None
    ) -> DraftRecord:
        sub = sanitize_subreddit(subreddit) or "reddit"
        brief = await self.get_product_brief()
        user_prompt = (
            f"Subreddit: r/{sub}\n\n"
            f"Reddit post to reply to (STAY 100% ON THIS TOPIC):\n{post_text[:2500]}\n\n"
            f"Optional product context (IGNORE COMPLETELY unless the Reddit post is directly about this exact topic):\n{brief}\n"
        )
        llm_data, llm_err = await self._call_llm_json(MANUAL_REPLY_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("body"):
            body = str(llm_data["body"]).strip()
            rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
        else:
            body = (
                "Really interesting point — I ran into a similar issue recently and found that "
                "keeping the workflow lightweight with strict filtering saved a ton of time. "
                "Curious what stack or approach you ended up going with?"
            )
            rules_note = llm_err or "Проверьте комментарий перед отправкой."

        snippet = re.sub(r"\s+", " ", post_text).strip()[:120]
        return await self.db.create_draft(
            kind="comment",
            subreddit=sub,
            task_prompt=f"Manual reply: {snippet}",
            target_url=post_url,
            target_title=snippet,
            title=f"Ответ для r/{sub}",
            body=body,
            rules_note=rules_note,
        )

    async def scan_subreddits_and_draft(
        self,
        subreddits: list[str] | None = None,
        *,
        max_drafts: int = 3,
    ) -> list[DraftRecord]:
        subs = subreddits if subreddits is not None else await self.db.list_subreddits()
        brief = await self.get_product_brief()
        rss_url = (await self.get_rss_url()).strip()
        created: list[DraftRecord] = []

        candidate_posts: list[RedditPost] = []
        if rss_url:
            rss_posts = await self.reddit.fetch_rss_feed(rss_url)
            if subs:
                allowed = {sanitize_subreddit(s).lower() for s in subs}
                filtered = [p for p in rss_posts if p.subreddit.lower() in allowed]
                candidate_posts.extend(filtered if filtered else rss_posts)
            else:
                candidate_posts.extend(rss_posts)

        if not candidate_posts:
            for sub in subs:
                posts = await self.reddit.fetch_posts(sub, sort="new", limit=15)
                candidate_posts.extend(posts)

        rules_cache: dict[str, list[str]] = {}

        for post in candidate_posts:
            if len(created) >= max_drafts:
                break
            if await self.db.is_post_seen(post.reddit_id):
                continue
            await self.db.mark_post_seen(post.reddit_id, post.subreddit)

            if not is_relevant_thread(post):
                continue

            sub_key = post.subreddit.lower()
            if sub_key not in rules_cache:
                rules_cache[sub_key] = await self.reddit.fetch_subreddit_rules(post.subreddit)
            rules = rules_cache[sub_key]
            rules_block = "\n".join(rules) if rules else "Avoid promo links; focus on helpful advice."

            user_prompt = (
                f"Subreddit: r/{post.subreddit}\n"
                f"Rules:\n{rules_block}\n\n"
                f"Thread title: {post.title}\n"
                f"Thread text:\n{post.selftext[:1500]}\n\n"
                f"Your product (mention ONLY if genuinely relevant & allowed): {brief}\n"
            )
            llm_data, llm_err = await self._call_llm_json(COMMENT_SYSTEM_PROMPT, user_prompt)

            if llm_data is not None:
                if not llm_data.get("should_reply"):
                    continue
                body = str(llm_data.get("body") or "").strip()
                if not body:
                    continue
                rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
            else:
                body = (
                    "What worked best for me was monitoring niche communities with tight keyword "
                    "filtering instead of competing on crowded job boards hours after posting. "
                    "Replying within the first 5–10 minutes with 2–3 relevant examples made the "
                    "biggest difference."
                )
                rules_note = llm_err or "Проверьте текст перед публикацией."

            draft = await self.db.create_draft(
                kind="comment",
                subreddit=post.subreddit,
                task_prompt=f"Reply to thread: {post.title}",
                target_thing_id=post.fullname,
                target_url=post.url,
                target_title=post.title,
                title=f"Комментарий в r/{post.subreddit}",
                body=body,
                rules_note=rules_note,
            )
            created.append(draft)

        return created

    async def rewrite_draft(
        self, draft_id: int, instruction: str, *, target_lang: str | None = None
    ) -> DraftRecord | None:
        draft = await self.db.get_draft(draft_id)
        if draft is None or draft.status != "pending":
            return None

        out_lang = target_lang if target_lang in {"ru", "en"} else draft.lang
        user_prompt = (
            f"Platform: {draft.platform}\n"
            f"Kind: {draft.kind}\n"
            f"Output language (KEEP THIS EXACT LANGUAGE): {'Russian (lang=ru)' if out_lang == 'ru' else 'English (lang=en)'}\n"
            f"Subreddit/target: {draft.subreddit}\n"
            f"Current title: {draft.title}\n"
            f"Current body:\n{draft.body}\n\n"
            f"Rewrite instruction: {instruction}\n"
        )
        llm_data, llm_err = await self._call_llm_json(REWRITE_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("body"):
            new_title = (
                str(llm_data.get("title") or draft.title).strip()[:200]
                if draft.kind == "post"
                else draft.title
            )
            new_body = str(llm_data["body"]).strip()
            new_note = str(llm_data.get("rules_note") or draft.rules_note).strip()[:240]
            new_url = (
                build_prefilled_submit_url(draft.subreddit, new_title, new_body)
                if draft.platform == "reddit" and draft.kind == "post"
                else draft.target_url
            )
            return await self.db.update_draft_content(
                draft_id,
                title=new_title,
                body=new_body,
                rules_note=new_note,
                target_url=new_url,
                lang=out_lang,
            )

        updated_body = draft.body
        if "короче" in instruction.lower() and len(updated_body) > 260:
            updated_body = updated_body[:257].rstrip() + "..."
        return await self.db.update_draft_content(
            draft_id,
            title=draft.title,
            body=updated_body,
            rules_note=llm_err or "Для ИИ-рерайта укажите LLM_PROVIDER=gemini и LLM_API_KEY в .env.",
        )

    async def publish_draft(self, draft_id: int) -> tuple[bool, str]:
        draft = await self.db.get_draft(draft_id)
        if draft is None:
            return False, "Черновик не найден."
        if draft.status != "pending":
            return False, f"Черновик уже имеет статус '{draft.status}'."

        if not self.settings.reddit_publish_enabled:
            return (
                False,
                "Reddit API не подключён. Нажмите кнопку «🔗 Открыть r/... с готовым текстом» ниже "
                "или скопируйте текст в 1 тап и опубликуйте вручную.",
            )

        published_24h = await self.db.count_published_last_24h()
        if published_24h >= self.settings.max_publishes_per_day:
            return (
                False,
                f"Сработал антибан-лимит: уже опубликовано {published_24h}/"
                f"{self.settings.max_publishes_per_day} за последние 24ч. "
                "Подождите или увеличьте MAX_PUBLISHES_PER_DAY в .env.",
            )

        try:
            if draft.kind == "post":
                url = await self.reddit.submit_self_post(
                    draft.subreddit, draft.title, draft.body
                )
            else:
                if not draft.target_thing_id:
                    return False, "У черновика комментария нет target_thing_id."
                url = await self.reddit.submit_comment(draft.target_thing_id, draft.body)
        except Exception as exc:
            logger.warning("Reddit publish failed for draft %s: %s", draft_id, exc)
            return False, f"Ошибка Reddit API: {exc}"

        await self.db.set_draft_status(draft_id, "published", published_url=url)
        return True, url
