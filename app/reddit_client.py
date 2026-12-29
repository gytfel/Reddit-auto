from __future__ import annotations

import html as html_lib
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import quote_plus

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

TAG_RE = re.compile(r"<[^>]+>")
SUB_FROM_URL_RE = re.compile(r"/r/([A-Za-z0-9_]+)", re.IGNORECASE)
POST_ID_FROM_URL_RE = re.compile(r"/comments/([A-Za-z0-9]+)", re.IGNORECASE)


def sanitize_subreddit(raw: str) -> str:
    cleaned = raw.strip().removeprefix("https://www.reddit.com/r/").removeprefix("http://www.reddit.com/r/")
    cleaned = cleaned.removeprefix("r/").removeprefix("/r/").strip("/")
    return re.sub(r"[^A-Za-z0-9_]", "", cleaned)


def build_prefilled_submit_url(subreddit: str, title: str, body: str) -> str:
    sub = sanitize_subreddit(subreddit) or "SideProject"
    base = f"https://www.reddit.com/r/{sub}/submit"
    encoded_title = quote_plus(title[:250])
    # Telegram inline URL buttons have a ~2000-byte practical limit; keep body safely sized
    max_body_chars = 650
    short_body = body.strip()
    if len(short_body) > max_body_chars:
        short_body = short_body[: max_body_chars - 3].rstrip() + "..."
    encoded_body = quote_plus(short_body)
    full = f"{base}?type=TEXT&title={encoded_title}&text={encoded_body}"
    if len(full) > 1900:
        full = f"{base}?type=TEXT&title={encoded_title}"
    return full


def _strip_html(raw: str) -> str:
    unescaped = html_lib.unescape(raw or "")
    text = TAG_RE.sub(" ", unescaped)
    return re.sub(r"\s+", " ", text).strip()


def parse_reddit_rss(xml_text: str, default_subreddit: str = "reddit") -> list[RedditPost]:
    """Parses official Reddit Atom (<feed>) or RSS (<rss>) XML into RedditPost objects."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("Failed parsing Reddit RSS XML: %s", exc)
        return []

    posts: list[RedditPost] = []
    # Atom namespace used by Reddit RSS feeds
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall("atom:entry", atom_ns)
    if not entries:
        entries = root.findall(".//entry")

    for entry in entries:
        title = (entry.findtext("atom:title", default="", namespaces=atom_ns) or entry.findtext("title") or "").strip()
        raw_id = (entry.findtext("atom:id", default="", namespaces=atom_ns) or entry.findtext("id") or "").strip()
        link_el = entry.find("atom:link", atom_ns)
        if link_el is None:
            link_el = entry.find("link")
        url = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
        content_raw = (
            entry.findtext("atom:content", default="", namespaces=atom_ns)
            or entry.findtext("content")
            or ""
        )
        cat_el = entry.find("atom:category", atom_ns)
        if cat_el is None:
            cat_el = entry.find("category")
        sub = ""
        if cat_el is not None:
            sub = sanitize_subreddit(cat_el.attrib.get("term", ""))
        if not sub and url:
            m = SUB_FROM_URL_RE.search(url)
            if m:
                sub = m.group(1)
        sub = sub or sanitize_subreddit(default_subreddit) or "reddit"

        rid = raw_id.removeprefix("t3_")
        if (not rid or "/" in rid) and url:
            m_id = POST_ID_FROM_URL_RE.search(url)
            if m_id:
                rid = m_id.group(1)
        if not rid or not title:
            continue

        posts.append(
            RedditPost(
                reddit_id=rid,
                fullname=f"t3_{rid}",
                subreddit=sub,
                title=title,
                selftext=_strip_html(content_raw)[:2000],
                url=url or f"https://www.reddit.com/r/{sub}/comments/{rid}/",
                score=0,
                num_comments=0,
            )
        )

    if posts:
        return posts

    # Standard RSS 2.0 <item> fallback
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        url = (item.findtext("link") or "").strip()
        desc = _strip_html(item.findtext("description") or "")
        m_id = POST_ID_FROM_URL_RE.search(url)
        rid = m_id.group(1) if m_id else (item.findtext("guid") or "").strip()
        m_sub = SUB_FROM_URL_RE.search(url)
        sub = m_sub.group(1) if m_sub else (sanitize_subreddit(default_subreddit) or "reddit")
        if not rid or not title:
            continue
        posts.append(
            RedditPost(
                reddit_id=rid,
                fullname=f"t3_{rid}",
                subreddit=sub,
                title=title,
                selftext=desc[:2000],
                url=url,
                score=0,
                num_comments=0,
            )
        )
    return posts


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
    """Async client for the official Reddit JSON / OAuth2 / RSS feeds."""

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
        sub = sanitize_subreddit(subreddit)
        if not sub:
            return []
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

    async def fetch_rss_feed(self, rss_url: str, default_subreddit: str = "reddit") -> list[RedditPost]:
        url = rss_url.strip()
        if not url:
            return []
        try:
            resp = await self._http.get(url)
            resp.raise_for_status()
            return parse_reddit_rss(resp.text, default_subreddit=default_subreddit)
        except Exception as exc:
            logger.warning("Failed fetching Reddit RSS feed %s: %s", url.split("?")[0], exc)
            return []

    async def fetch_posts(
        self, subreddit: str, *, sort: str = "new", limit: int = 15
    ) -> list[RedditPost]:
        sub = sanitize_subreddit(subreddit)
        if not sub:
            return []
        try:
            data = await self._api_get(
                f"/r/{sub}/{sort}.json",
                params={"limit": min(max(limit, 1), 50), "raw_json": 1},
            )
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
        except Exception as exc:
            logger.warning("Failed fetching JSON r/%s/%s (%s), trying RSS fallback", sub, sort, exc)
            return await self.fetch_rss_feed(
                f"https://www.reddit.com/r/{sub}/{sort}.rss?limit={min(max(limit, 1), 25)}",
                default_subreddit=sub,
            )

    async def submit_self_post(self, subreddit: str, title: str, body: str) -> str:
        token = await self._get_access_token()
        sub = sanitize_subreddit(subreddit)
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
