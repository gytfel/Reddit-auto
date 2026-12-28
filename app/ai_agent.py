from __future__ import annotations

import json
import logging
import re

import httpx

from app.config import Settings
from app.db import Database, DraftRecord
from app.reddit_client import RedditClient, RedditPost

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
    "side project",
    "feedback",
    "roast my",
    "how do you find",
    "looking for tools",
    "where do you find",
    "first clients",
    "клиент",
    "заказ",
    "фриланс",
)

POST_SYSTEM_PROMPT = """You are an experienced indie developer writing an authentic, value-first Reddit post.
Rules you MUST follow:
1. Respect the subreddit's rules strictly. If self-promotion or links are restricted, do NOT include promotional links — write a genuine build-in-public story, lessons learned, or discussion question instead.
2. Sound like a real developer talking to peers: concise, honest, specific, zero marketing buzzwords ("game-changer", "revolutionary", "unlock").
3. Include real technical/practical details (architecture, challenges, numbers, or open questions for the community).
4. Write in the same language as the subreddit (English for English subreddits, Russian only if the user explicitly asks for Russian).

Return STRICT JSON with no markdown wrapper:
{
  "title": "<compelling non-clickbait Reddit post title, max 140 chars>",
  "body": "<full Reddit post text in clean Markdown>",
  "rules_note": "<short Russian reminder about subreddit rules / whether links are safe here, max 180 chars>"
}"""

COMMENT_SYSTEM_PROMPT = """You are an experienced developer helping someone on Reddit.
Read the Reddit thread and the subreddit rules carefully.
Decide if you can leave a genuinely helpful, non-spammy comment.
Rules:
1. At least 85% of the comment must directly answer the OP's question with practical, actionable advice.
2. Mention the developer's product ONLY if it naturally fits AND subreddit rules allow it; NEVER push hard or drop unsolicited promotional links. If self-promo is forbidden, give pure helpful advice with zero mention of the product.
3. Sound like a normal Reddit user — casual, concise, specific, no corporate fluff.
4. If the thread is irrelevant or replying would look spammy, set "should_reply": false.

Return STRICT JSON with no markdown wrapper:
{
  "should_reply": true/false,
  "body": "<helpful Reddit comment text in Markdown, or empty string if should_reply=false>",
  "rules_note": "<short Russian explanation of why this thread fits & rule check, max 180 chars>"
}"""

REWRITE_SYSTEM_PROMPT = """You rewrite a Reddit draft based on the user's instruction while keeping it natural, human, concise, and compliant with Reddit anti-spam culture.
Return STRICT JSON with no markdown wrapper:
{
  "title": "<updated title, or keep original if comment>",
  "body": "<updated Markdown text>",
  "rules_note": "<short Russian note about what changed>"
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

    async def _call_llm_json(self, system_prompt: str, user_prompt: str) -> dict | None:
        provider = self.settings.llm_provider.strip().lower()
        api_key = self.settings.llm_api_key.strip()
        if provider == "heuristic" or not api_key:
            return None

        try:
            if provider == "gemini":
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.settings.llm_model}:generateContent"
                )
                payload = {
                    "system_instruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"parts": [{"text": user_prompt[:5000]}]}],
                    "generationConfig": {
                        "temperature": 0.6,
                        "responseMimeType": "application/json",
                    },
                }
                resp = await self._llm_http.post(url, params={"key": api_key}, json=payload)
                resp.raise_for_status()
                raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return _clean_json_text(raw)

            if provider == "openai_compatible":
                url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
                resp = await self._llm_http.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.6,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt[:5000]},
                        ],
                    },
                )
                resp.raise_for_status()
                raw = resp.json()["choices"][0]["message"]["content"]
                return _clean_json_text(raw)
        except Exception as exc:
            logger.warning("LLM call failed (%s); falling back to template", exc)
            return None
        return None

    async def draft_post_from_task(self, subreddit: str, task_prompt: str) -> DraftRecord:
        sub = subreddit.removeprefix("r/").removeprefix("/r/").strip("/")
        rules = await self.reddit.fetch_subreddit_rules(sub)
        hot_posts = await self.reddit.fetch_posts(sub, sort="hot", limit=5)
        brief = await self.get_product_brief()

        rules_block = "\n".join(rules) if rules else "No public rules fetched; avoid direct self-promo links."
        hot_titles = "\n".join(f"- {p.title}" for p in hot_posts) or "N/A"

        user_prompt = (
            f"Target subreddit: r/{sub}\n\n"
            f"Subreddit rules:\n{rules_block}\n\n"
            f"Recent popular post titles in r/{sub} (match this style):\n{hot_titles}\n\n"
            f"Product context:\n{brief}\n\n"
            f"User's task for this post:\n{task_prompt}\n"
        )

        llm_data = await self._call_llm_json(POST_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("title") and llm_data.get("body"):
            title = str(llm_data["title"]).strip()[:200]
            body = str(llm_data["body"]).strip()
            rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
        else:
            title = f"Built a small tool: {task_prompt[:95].strip()}"
            body = (
                f"Hey r/{sub},\n\n"
                f"{task_prompt.strip()}\n\n"
                f"Context: {brief}\n\n"
                "Curious how others here solve this — happy to share technical details "
                "or lessons learned if anyone wants to discuss!"
            )
            rules_note = (
                "Шаблонный черновик (добавьте LLM_API_KEY в .env для полноценной ИИ-генерации). "
                + (
                    f"Прочитано правил сабреддита: {len(rules)}."
                    if rules
                    else "Проверьте правила сабреддита перед публикацией."
                )
            )

        return await self.db.create_draft(
            kind="post",
            subreddit=sub,
            task_prompt=task_prompt,
            title=title,
            body=body,
            rules_note=rules_note,
            target_url=f"https://www.reddit.com/r/{sub}/submit",
        )

    async def scan_subreddits_and_draft(
        self,
        subreddits: list[str] | None = None,
        *,
        max_drafts: int = 3,
    ) -> list[DraftRecord]:
        subs = subreddits if subreddits is not None else await self.db.list_subreddits()
        brief = await self.get_product_brief()
        created: list[DraftRecord] = []

        for sub in subs:
            if len(created) >= max_drafts:
                break
            posts = await self.reddit.fetch_posts(sub, sort="new", limit=15)
            rules: list[str] | None = None

            for post in posts:
                if len(created) >= max_drafts:
                    break
                if await self.db.is_post_seen(post.reddit_id):
                    continue
                await self.db.mark_post_seen(post.reddit_id, post.subreddit)

                if not is_relevant_thread(post):
                    continue

                if rules is None:
                    rules = await self.reddit.fetch_subreddit_rules(sub)
                rules_block = "\n".join(rules) if rules else "Avoid promo links; focus on helpful advice."

                user_prompt = (
                    f"Subreddit: r/{post.subreddit}\n"
                    f"Rules:\n{rules_block}\n\n"
                    f"Thread title: {post.title}\n"
                    f"Thread text:\n{post.selftext[:1500]}\n\n"
                    f"Your product (mention ONLY if genuinely relevant & allowed): {brief}\n"
                )
                llm_data = await self._call_llm_json(COMMENT_SYSTEM_PROMPT, user_prompt)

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
                    rules_note = (
                        "Релевантный тред (шаблон без LLM_API_KEY — проверьте текст перед публикацией)."
                    )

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

    async def rewrite_draft(self, draft_id: int, instruction: str) -> DraftRecord | None:
        draft = await self.db.get_draft(draft_id)
        if draft is None or draft.status != "pending":
            return None

        user_prompt = (
            f"Kind: {draft.kind}\n"
            f"Subreddit: r/{draft.subreddit}\n"
            f"Current title: {draft.title}\n"
            f"Current body:\n{draft.body}\n\n"
            f"Rewrite instruction: {instruction}\n"
        )
        llm_data = await self._call_llm_json(REWRITE_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("body"):
            new_title = (
                str(llm_data.get("title") or draft.title).strip()[:200]
                if draft.kind == "post"
                else draft.title
            )
            new_body = str(llm_data["body"]).strip()
            new_note = str(llm_data.get("rules_note") or draft.rules_note).strip()[:240]
            return await self.db.update_draft_content(
                draft_id, title=new_title, body=new_body, rules_note=new_note
            )

        updated_body = draft.body
        if "короче" in instruction.lower() and len(updated_body) > 260:
            updated_body = updated_body[:257].rstrip() + "..."
        return await self.db.update_draft_content(
            draft_id,
            title=draft.title,
            body=updated_body,
            rules_note="Для ИИ-рерайта укажите LLM_PROVIDER=gemini и LLM_API_KEY в .env.",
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
                "Reddit API не подключён в .env (REDDIT_CLIENT_ID / SECRET / USERNAME / PASSWORD). "
                "Скопируйте текст вручную и перейдите по кнопке-ссылке на Reddit.",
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
