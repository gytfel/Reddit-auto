from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram Bot
    bot_token: str = Field(default="", alias="BOT_TOKEN")
    allowed_user_ids_raw: str = Field(default="", alias="ALLOWED_USER_IDS")

    # LLM
    llm_provider: str = Field(default="heuristic", alias="LLM_PROVIDER")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="gemini-2.5-flash", alias="LLM_MODEL")
    llm_base_url: str = Field(default="https://api.openai.com/v1", alias="LLM_BASE_URL")

    # Reddit OAuth2 (script app) + Official personal RSS feed (reddit.com/prefs/feeds)
    reddit_client_id: str = Field(default="", alias="REDDIT_CLIENT_ID")
    reddit_client_secret: str = Field(default="", alias="REDDIT_CLIENT_SECRET")
    reddit_username: str = Field(default="", alias="REDDIT_USERNAME")
    reddit_password: str = Field(default="", alias="REDDIT_PASSWORD")
    reddit_rss_url: str = Field(default="", alias="REDDIT_RSS_URL")
    reddit_user_agent: str = Field(
        default="python:reddit-auto-ai-assistant:1.0", alias="REDDIT_USER_AGENT"
    )

    # Behavior & safety
    product_brief: str = Field(
        default=(
            "A Telegram bot with an AI spam filter that monitors freelance job chats 24/7 "
            "and notifies freelancers about real client requests."
        ),
        alias="PRODUCT_BRIEF",
    )
    scan_interval_minutes: int = Field(default=0, alias="SCAN_INTERVAL_MINUTES")
    max_publishes_per_day: int = Field(default=3, alias="MAX_PUBLISHES_PER_DAY")

    # Storage
    db_path: str = Field(default="data/reddit_auto.db", alias="DB_PATH")
    subreddits_file: str = Field(default="subreddits.txt", alias="SUBREDDITS_FILE")

    @property
    def allowed_user_ids(self) -> set[int]:
        ids: set[int] = set()
        for chunk in self.allowed_user_ids_raw.split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                ids.add(int(chunk))
        return ids

    @property
    def reddit_publish_enabled(self) -> bool:
        return bool(
            self.reddit_client_id.strip()
            and self.reddit_client_secret.strip()
            and self.reddit_username.strip()
            and self.reddit_password.strip()
        )

    def load_default_subreddits(self) -> list[str]:
        path = Path(self.subreddits_file)
        if not path.exists():
            return []
        subs: list[str] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            cleaned = line.removeprefix("r/").removeprefix("/r/").strip("/")
            if cleaned:
                subs.append(cleaned)
        return subs


def load_settings() -> Settings:
    return Settings()
