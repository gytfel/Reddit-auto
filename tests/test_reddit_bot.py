from __future__ import annotations

from app.ai_agent import RedditAIAgent, is_relevant_thread
from app.bot import draft_keyboard, render_draft_text
from app.config import Settings
from app.db import Database
from app.reddit_client import (
    RedditPost,
    build_prefilled_submit_url,
    parse_reddit_rss,
    sanitize_subreddit,
)


SAMPLE_ATOM_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>t3_rss777</id>
    <title>How do you find freelance clients faster with a Telegram bot?</title>
    <link href="https://www.reddit.com/r/freelance/comments/rss777/find_clients/" />
    <category term="freelance" />
    <content type="html">&lt;p&gt;Looking for practical advice on finding clients.&lt;/p&gt;</content>
  </entry>
</feed>
"""


class FakeRedditClient:
    def __init__(self) -> None:
        self.submitted_posts: list[tuple[str, str, str]] = []
        self.submitted_comments: list[tuple[str, str]] = []

    async def close(self) -> None:
        return None

    async def fetch_subreddit_rules(self, subreddit: str) -> list[str]:
        return ["- No spam: Share real experience, not blatant ads."]

    async def fetch_rss_feed(self, rss_url: str, default_subreddit: str = "reddit") -> list[RedditPost]:
        return parse_reddit_rss(SAMPLE_ATOM_RSS, default_subreddit=default_subreddit)

    async def fetch_posts(
        self, subreddit: str, *, sort: str = "new", limit: int = 15
    ) -> list[RedditPost]:
        return [
            RedditPost(
                reddit_id="post1",
                fullname="t3_post1",
                subreddit=subreddit,
                title="How do you find freelance clients faster in 2026?",
                selftext="Job boards are crowded, looking for better strategies.",
                url=f"https://www.reddit.com/r/{subreddit}/comments/post1/find_clients/",
                score=22,
                num_comments=8,
            ),
            RedditPost(
                reddit_id="post2",
                fullname="t3_post2",
                subreddit=subreddit,
                title="Morning coffee view",
                selftext="Nice sunrise today.",
                url=f"https://www.reddit.com/r/{subreddit}/comments/post2/coffee/",
                score=40,
                num_comments=4,
            ),
        ]

    async def submit_self_post(self, subreddit: str, title: str, body: str) -> str:
        self.submitted_posts.append((subreddit, title, body))
        return f"https://www.reddit.com/r/{subreddit}/comments/created1/"

    async def submit_comment(self, thing_id: str, body: str) -> str:
        self.submitted_comments.append((thing_id, body))
        return "https://www.reddit.com/r/freelance/comments/post1/comment/c1/"


def test_sanitize_and_prefill_url() -> None:
    assert sanitize_subreddit("r/SideProject,") == "SideProject"
    assert sanitize_subreddit("https://www.reddit.com/r/TelegramBots/") == "TelegramBots"

    url = build_prefilled_submit_url("SideProject,", "Hello Reddit", "Line 1\nLine 2")
    assert url.startswith("https://www.reddit.com/r/SideProject/submit?type=TEXT&title=")
    assert "Hello+Reddit" in url
    assert "Line+1" in url


def test_parse_reddit_atom_rss() -> None:
    posts = parse_reddit_rss(SAMPLE_ATOM_RSS)
    assert len(posts) == 1
    assert posts[0].reddit_id == "rss777"
    assert posts[0].subreddit == "freelance"
    assert "practical advice" in posts[0].selftext


def test_is_relevant_thread() -> None:
    relevant = RedditPost(
        reddit_id="1",
        fullname="t3_1",
        subreddit="freelance",
        title="Where do you find freelance clients as a solo dev?",
        selftext="Upwork has way too much competition.",
        url="https://reddit.com/1",
        score=10,
        num_comments=3,
    )
    irrelevant = RedditPost(
        reddit_id="2",
        fullname="t3_2",
        subreddit="pics",
        title="Sunset photo",
        selftext="Took this on vacation.",
        url="https://reddit.com/2",
        score=50,
        num_comments=2,
    )
    assert is_relevant_thread(relevant) is True
    assert is_relevant_thread(irrelevant) is False


async def test_subreddits_and_product_brief_persistence() -> None:
    db = Database(":memory:")
    await db.connect()
    try:
        await db.seed_subreddits_if_empty(["SideProject", "freelance"])
        assert await db.list_subreddits() == ["freelance", "SideProject"]

        await db.add_subreddit("r/TelegramBots")
        assert "TelegramBots" in await db.list_subreddits()

        removed = await db.remove_subreddit("freelance")
        assert removed is True
        assert "freelance" not in await db.list_subreddits()

        await db.set_kv("product_brief", "My updated bot description")
        assert await db.get_kv("product_brief") == "My updated bot description"
    finally:
        await db.close()


async def test_draft_scan_reply_and_antiban_limit() -> None:
    settings = Settings(
        BOT_TOKEN="test:token",
        ALLOWED_USER_IDS="12345",
        LLM_PROVIDER="heuristic",
        REDDIT_CLIENT_ID="cid",
        REDDIT_CLIENT_SECRET="csec",
        REDDIT_USERNAME="indiedev",
        REDDIT_PASSWORD="pwd",
        MAX_PUBLISHES_PER_DAY=1,
        DB_PATH=":memory:",
    )
    db = Database(":memory:")
    await db.connect()
    await db.seed_subreddits_if_empty(["freelance"])
    fake_reddit = FakeRedditClient()
    agent = RedditAIAgent(db=db, settings=settings, reddit_client=fake_reddit)  # type: ignore[arg-type]

    try:
        post_draft = await agent.draft_post_from_task(
            "SideProject,",
            "Share lessons from building a Python freelance job radar bot",
        )
        assert post_draft.kind == "post"
        assert post_draft.subreddit == "SideProject"
        assert post_draft.target_url is not None and "submit?type=TEXT" in post_draft.target_url
        assert "SideProject" in render_draft_text(post_draft)
        assert draft_keyboard(post_draft, can_publish_api=False) is not None

        # Manual reply draft
        reply_draft = await agent.draft_reply_to_text(
            "I built a Telegram bot to archive deleted messages, looking for feedback!",
            subreddit="TelegramBots",
            post_url="https://www.reddit.com/r/TelegramBots/comments/abc/test/",
        )
        assert reply_draft.kind == "comment"
        assert reply_draft.subreddit == "TelegramBots"

        # RSS scan flow
        await db.set_kv("reddit_rss_url", "https://www.reddit.com/.rss?feed=demo")
        scanned = await agent.scan_subreddits_and_draft(max_drafts=3)
        assert len(scanned) == 1
        assert scanned[0].target_thing_id == "t3_rss777"

        # Deduplication on repeat scan
        assert await agent.scan_subreddits_and_draft(max_drafts=3) == []

        # Rewrite works
        rewritten = await agent.rewrite_draft(post_draft.id, "Сделай короче")
        assert rewritten is not None

        # Publish first succeeds
        ok1, url1 = await agent.publish_draft(post_draft.id)
        assert ok1 is True
        assert "reddit.com/r/SideProject" in url1
        assert len(fake_reddit.submitted_posts) == 1

        # Second publish within 24h blocked by anti-ban cap (max=1)
        ok2, err2 = await agent.publish_draft(scanned[0].id)
        assert ok2 is False
        assert "антибан-лимит" in err2
        assert len(fake_reddit.submitted_comments) == 0
    finally:
        await agent.close()
        await db.close()


async def test_publish_requires_reddit_credentials() -> None:
    settings = Settings(BOT_TOKEN="test:token", LLM_PROVIDER="heuristic", DB_PATH=":memory:")
    db = Database(":memory:")
    await db.connect()
    fake_reddit = FakeRedditClient()
    agent = RedditAIAgent(db=db, settings=settings, reddit_client=fake_reddit)  # type: ignore[arg-type]
    try:
        draft = await agent.draft_post_from_task("SideProject", "Demo task for Reddit")
        ok, msg = await agent.publish_draft(draft.id)
        assert ok is False
        assert "Reddit API не подключён" in msg
    finally:
        await agent.close()
        await db.close()


def test_setup_env_helpers_and_key_detection(tmp_path) -> None:
    from scripts.setup_env import apply_env_updates, is_env_configured, normalize_provider_input

    assert normalize_provider_input("AQ.Ab8RNTestKey") == ("gemini", "AQ.Ab8RNTestKey")
    assert normalize_provider_input("AIzaSyDemoKey") == ("gemini", "AIzaSyDemoKey")
    assert normalize_provider_input("sk-or-v1-demo") == ("openai_compatible", "sk-or-v1-demo")
    assert normalize_provider_input("gemini") == ("gemini", "")

    env_file = tmp_path / ".env"
    assert is_env_configured(env_file) is False

    template = "# header\nBOT_TOKEN=123:REPLACE_WITH_YOUR_REDDIT_BOT_TOKEN\nALLOWED_USER_IDS=123456789\n"
    env_file.write_text(template, encoding="utf-8")
    assert is_env_configured(env_file) is False

    updated = apply_env_updates(
        template,
        {"BOT_TOKEN": "555:REAL_TOKEN", "ALLOWED_USER_IDS": "4242"},
    )
    env_file.write_text(updated, encoding="utf-8")
    assert is_env_configured(env_file) is True
    assert "# header" in updated
    assert "ALLOWED_USER_IDS=4242" in updated
