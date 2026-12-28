from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class RedditPost:
    reddit_id: str
    fullname: str
    subreddit: str
    title: str
    selftext: str
    url: str
    score: int
    num_comments: int


class RedditClient:
    """Async client for the official Reddit JSON / OAuth2 API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ua = settings.reddit_user_agent.strip() or "python:reddit-auto-ai-assistant:1.0"
        if settings.reddit_username.strip() and "(by /u/" not in ua:
            ua = f"{ua} (by /u/{settings.reddit_username.strip()})"
        self.user_agent = ua
        self._http = httpx.AsyncClient(
            timeout=20.0,
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
        )
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    async def close(self) -> None:
        await self._http.aclose()

    async def _get_access_token(self) -> str:
        if not self.settings.reddit_publish_enabled:
            raise RuntimeError(
                "Reddit OAuth не настроен в .env (нужны REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, "
                "REDDIT_USERNAME, REDDIT_PASSWORD)."
            )
        now = time.monotonic()
        if self._access_token and now < self._token_expires_at - 60:
            return self._access_token

        resp = await self._http.post(
            "https://www.reddit.com/api/v1/access_token",
            auth=(
                self.settings.reddit_client_id.strip(),
                self.settings.reddit_client_secret.strip(),
            ),
            data={
                "grant_type": "password",
                "username": self.settings.reddit_username.strip(),
                "password": self.settings.reddit_password.strip(),
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if "access_token" not in payload:
            raise RuntimeError(f"Reddit OAuth error: {payload}")
        self._access_token = str(payload["access_token"])
        self._token_expires_at = now + float(payload.get("expires_in", 3600))
        return self._access_token

    async def _api_get(self, path: str, params: dict | None = None) -> dict:
        if self.settings.reddit_publish_enabled:
            token = await self._get_access_token()
            url = f"https://oauth.reddit.com{path}"
            headers = {"Authorization": f"bearer {token}"}
        else:
            url = f"https://www.reddit.com{path}"
            headers = {}
        resp = await self._http.get(url, params=params, headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def fetch_subreddit_rules(self, subreddit: str) -> list[str]:
        sub = subreddit.removeprefix("r/").strip("/")
        try:
            data = await self._api_get(f"/r/{sub}/about/rules.json")
            rules = data.get("rules", [])
            result: list[str] = []
            for r in rules[:10]:
                short_name = (r.get("short_name") or "").strip()
                desc = (r.get("description") or "").strip().replace("\n", " ")
                if short_name:
                    line = f"- {short_name}"
                    if desc:
                        line += f": {desc[:160]}"
                    result.append(line)
            return result
        except Exception as exc:
            logger.warning("Failed fetching rules for r/%s: %s", sub, exc)
            return []

    async def fetch_posts(
        self, subreddit: str, *, sort: str = "new", limit: int = 15
    ) -> list[RedditPost]:
        sub = subreddit.removeprefix("r/").strip("/")
        try:
            data = await self._api_get(
                f"/r/{sub}/{sort}.json",
                params={"limit": min(max(limit, 1), 50), "raw_json": 1},
            )
        except Exception as exc:
            logger.warning("Failed fetching r/%s/%s: %s", sub, sort, exc)
            return []

        children = data.get("data", {}).get("children", [])
        posts: list[RedditPost] = []
        for child in children:
            item = child.get("data") or {}
            if item.get("stickied"):
                continue
            rid = str(item.get("id") or "")
            if not rid:
                continue
            permalink = str(item.get("permalink") or "")
            full_url = f"https://www.reddit.com{permalink}" if permalink else str(item.get("url") or "")
            posts.append(
                RedditPost(
                    reddit_id=rid,
                    fullname=str(item.get("name") or f"t3_{rid}"),
                    subreddit=str(item.get("subreddit") or sub),
                    title=str(item.get("title") or "").strip(),
                    selftext=str(item.get("selftext") or "").strip(),
                    url=full_url,
                    score=int(item.get("score") or 0),
                    num_comments=int(item.get("num_comments") or 0),
                )
            )
        return posts

    async def submit_self_post(self, subreddit: str, title: str, body: str) -> str:
        token = await self._get_access_token()
        sub = subreddit.removeprefix("r/").strip("/")
        resp = await self._http.post(
            "https://oauth.reddit.com/api/submit",
            headers={"Authorization": f"bearer {token}"},
            data={
                "api_type": "json",
                "kind": "self",
                "sr": sub,
                "title": title[:300],
                "text": body,
                "resubmit": "true",
            },
        )
        resp.raise_for_status()
        payload = resp.json().get("json", {})
        errors = payload.get("errors") or []
        if errors:
            raise RuntimeError(f"Reddit отклонил пост: {errors}")
        url = payload.get("data", {}).get("url") or f"https://www.reddit.com/r/{sub}/new/"
        return str(url)

    async def submit_comment(self, thing_id: str, body: str) -> str:
        token = await self._get_access_token()
        resp = await self._http.post(
            "https://oauth.reddit.com/api/comment",
            headers={"Authorization": f"bearer {token}"},
            data={
                "api_type": "json",
                "thing_id": thing_id,
                "text": body,
            },
        )
        resp.raise_for_status()
        payload = resp.json().get("json", {})
        errors = payload.get("errors") or []
        if errors:
            raise RuntimeError(f"Reddit отклонил комментарий: {errors}")
        things = payload.get("data", {}).get("things") or []
        if things:
            permalink = things[0].get("data", {}).get("permalink")
            if permalink:
                return f"https://www.reddit.com{permalink}"
        return "https://www.reddit.com/"
