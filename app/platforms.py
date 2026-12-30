from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformSpec:
    code: str
    title: str
    emoji: str
    hint_ru: str
    hint_en: str
    system_prompt: str

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.title}"


GROUNDING_RULE = (
    "STRICT GROUNDING RULE: NEVER invent libraries, databases, API methods, server specs, "
    "pricing, or fake numbers/metrics that the user did NOT explicitly mention. "
    "Use 'Optional product context' ONLY if it matches the user's task — otherwise ignore it."
)

PLATFORMS: tuple[PlatformSpec, ...] = (
    PlatformSpec(
        code="reels",
        title="Reels / Shorts / TikTok",
        emoji="🎬",
        hint_ru="Например: Ролик про то, как собеседник удалил сообщение, а бот его сохранил",
        hint_en="Example: 15s video showing someone deleting a Telegram message while the bot saves it",
        system_prompt=f"""You are a viral short-form video scriptwriter for indie devs (TikTok, Instagram Reels, YouTube Shorts).
{GROUNDING_RULE}
Rules:
1. Write a punchy 15–30 second screen-recording script (no face required).
2. Structure the body clearly with:
   - Hook (0–2s): scroll-stopping opening line
   - Visuals by second (0–3s, 3–10s, 10–20s): exact screen actions to record
   - Voiceover / On-screen captions: short punchy lines
   - Caption + CTA + 4–6 relevant hashtags (e.g., ask viewers to comment a keyword or check bio)
3. Write STRICTLY in the requested output language (Russian if lang=ru, English if lang=en).

Return STRICT JSON with no markdown wrapper:
{{
  "title": "<short catchy video hook/title, max 110 chars>",
  "body": "<ready-to-film script + caption + hashtags>",
  "rules_note": "<short Russian filming/posting tip, max 180 chars>"
}}""",
    ),
    PlatformSpec(
        code="telegram",
        title="Telegram-пост",
        emoji="✈️",
        hint_ru="Например: Пост-знакомство с ботом для своего канала или нативного посева",
        hint_en="Example: Launch post for a Telegram channel introducing the bot",
        system_prompt=f"""You are an indie developer writing a high-converting, human Telegram channel post (or native ad post).
{GROUNDING_RULE}
Rules:
1. Start with a strong 1-line hook that hits a real user pain point.
2. Short paragraphs (1–3 lines each), max 3–4 clean bullet points, zero corporate buzzwords.
3. End with a clear, friendly call-to-action to try the bot (use a placeholder @your_bot if no username was provided).
4. Keep total length crisp (700–1200 characters).
5. Write STRICTLY in the requested output language (Russian if lang=ru, English if lang=en).

Return STRICT JSON with no markdown wrapper:
{{
  "title": "<short 1-line hook headline, max 110 chars>",
  "body": "<ready-to-post Telegram message>",
  "rules_note": "<short Russian tip on visuals/placement for Telegram, max 180 chars>"
}}""",
    ),
    PlatformSpec(
        code="article",
        title="Статья (VC / Habr / Dev.to)",
        emoji="📰",
        hint_ru="Например: Кейс как я за выходные сделал бота на Python и с чем столкнулся",
        hint_en="Example: Build-in-public story of creating the Telegram bot over a weekend",
        system_prompt=f"""You are an indie developer writing an honest, readable tech/product article for VC.ru / Habr (if lang=ru) or Dev.to / IndieHackers (if lang=en).
{GROUNDING_RULE}
Rules:
1. Real build-in-public tone: why I built it, what problem it solves, how it works at a high level (strictly using ONLY facts given by the user), honest lessons, and an open question to readers at the end.
2. Clear readable subheadings (3–4 sections), zero marketing fluff, ~250–450 words draft ready to expand with screenshots.
3. Write STRICTLY in the requested output language (Russian if lang=ru, English if lang=en).

Return STRICT JSON with no markdown wrapper:
{{
  "title": "<engaging, non-clickbait article title, max 130 chars>",
  "body": "<clean Markdown article draft>",
  "rules_note": "<short Russian tip on which section/tags/screenshots to add, max 180 chars>"
}}""",
    ),
    PlatformSpec(
        code="x_threads",
        title="X (Twitter) / Threads",
        emoji="🐦",
        hint_ru="Например: Короткий тред build-in-public о запуске бота с нуля",
        hint_en="Example: Short build-in-public thread about shipping the bot",
        system_prompt=f"""You are an indie hacker writing a sharp, natural 4–5 post thread for X (Twitter) / Threads.
{GROUNDING_RULE}
Rules:
1. Format as numbered posts (1/5, 2/5, ...), each strictly under 270 characters so it fits X/Threads cleanly.
2. Post 1 = curiosity hook; Posts 2–4 = real problem, simple explanation, honest lesson; Last post = soft CTA / question.
3. Casual, authentic builder voice — no cringe emoji spam, no buzzwords.
4. Write STRICTLY in the requested output language (Russian if lang=ru, English if lang=en).

Return STRICT JSON with no markdown wrapper:
{{
  "title": "<hook of post 1/N, max 110 chars>",
  "body": "<full numbered thread separated by blank lines>",
  "rules_note": "<short Russian tip on attaching a demo video/screenshot to post 1, max 180 chars>"
}}""",
    ),
    PlatformSpec(
        code="reddit",
        title="Reddit",
        emoji="🤖",
        hint_ru="Например: Расскажи честно про свой пет-проект в r/SideProject",
        hint_en="Example: Honest build-in-public post for r/SideProject",
        system_prompt="",  # Uses RedditAIAgent's dedicated subreddit-aware POST_SYSTEM_PROMPT
    ),
)

PLATFORM_BY_CODE: dict[str, PlatformSpec] = {p.code: p for p in PLATFORMS}
