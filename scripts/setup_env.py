from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
ENV_EXAMPLE_PATH = ROOT / ".env.example"

PLACEHOLDER_MARKER = "REPLACE_WITH_YOUR"
VALID_PROVIDERS = {"gemini", "openai_compatible", "heuristic"}


def parse_env_lines(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def is_env_configured(env_path: Path = ENV_PATH) -> bool:
    if not env_path.exists():
        return False
    values = parse_env_lines(env_path.read_text(encoding="utf-8"))
    token = values.get("BOT_TOKEN", "").strip()
    return bool(token) and PLACEHOLDER_MARKER not in token


def apply_env_updates(template_text: str, updates: dict[str, str]) -> str:
    seen: set[str] = set()
    out_lines: list[str] = []
    for raw_line in template_text.splitlines():
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                out_lines.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out_lines.append(raw_line)

    for key, val in updates.items():
        if key not in seen:
            out_lines.append(f"{key}={val}")

    return "\n".join(out_lines).rstrip("\n") + "\n"


def _ask(prompt: str, *, required: bool = False, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            raw = input(f"{prompt}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nНастройка отменена.")
            sys.exit(1)
        if raw:
            return raw
        if default:
            return default
        if not required:
            return ""
        print("  Это поле обязательно. Попробуйте ещё раз.")


def normalize_provider_input(raw_provider: str) -> tuple[str, str]:
    """Detects if user accidentally pasted an API key into LLM_PROVIDER."""
    cleaned = raw_provider.strip()
    low = cleaned.lower()
    if low in VALID_PROVIDERS:
        return low, ""
    if cleaned.startswith(("AIza", "AQ.")):
        return "gemini", cleaned
    if cleaned.startswith(("sk-", "gsk_")):
        return "openai_compatible", cleaned
    return "gemini", ""


def run_interactive_setup(env_path: Path = ENV_PATH, example_path: Path = ENV_EXAMPLE_PATH) -> None:
    base_text = (
        env_path.read_text(encoding="utf-8")
        if env_path.exists()
        else example_path.read_text(encoding="utf-8")
    )
    existing = parse_env_lines(base_text)

    print("\n=== Настройка Reddit Auto AI Bot (.env) ===")
    print("Нажимайте Enter, чтобы оставить значение по умолчанию или пропустить опциональные поля.\n")

    current_token = existing.get("BOT_TOKEN", "")
    if PLACEHOLDER_MARKER in current_token:
        current_token = ""
    bot_token = _ask("1. BOT_TOKEN (отдельный бот от @BotFather)", required=True, default=current_token)

    current_allowed = existing.get("ALLOWED_USER_IDS", "")
    if current_allowed == "123456789":
        current_allowed = ""
    allowed_ids = _ask(
        "2. ALLOWED_USER_IDS — ваш Telegram ID (узнать у @userinfobot)",
        default=current_allowed,
    )

    existing_provider = existing.get("LLM_PROVIDER", "gemini")
    if existing_provider.lower() not in VALID_PROVIDERS:
        existing_provider = "gemini"

    raw_provider = _ask(
        "3. LLM_PROVIDER — введите слово gemini, openai_compatible или heuristic (НЕ ключ!)",
        default=existing_provider,
    )
    llm_provider, detected_key = normalize_provider_input(raw_provider)
    llm_api_key = detected_key
    if detected_key:
        print(f"  [!] Распознан API-ключ — автоматически ставлю LLM_PROVIDER={llm_provider} и сохраняю ключ.")

    llm_model = existing.get("LLM_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash"
    llm_base_url = existing.get("LLM_BASE_URL", "https://api.openai.com/v1")

    if llm_provider in {"gemini", "openai_compatible"}:
        if not llm_api_key:
            llm_api_key = _ask(
                "4. LLM_API_KEY (ключ Gemini AIza.../AQ.... или OpenRouter/DeepSeek, Enter чтобы пропустить)",
                default=existing.get("LLM_API_KEY", ""),
            )
        llm_model = _ask("5. LLM_MODEL", default=llm_model)
        if llm_provider == "openai_compatible":
            llm_base_url = _ask("6. LLM_BASE_URL", default=llm_base_url)
        if not llm_api_key:
            llm_provider = "heuristic"

    print("\n--- Reddit (опционально; можно нажать Enter и настроить потом внутри бота) ---")
    reddit_rss_url = _ask(
        "7. REDDIT_RSS_URL (RSS-ссылка из reddit.com/prefs/feeds/, Enter чтобы пропустить)",
        default=existing.get("REDDIT_RSS_URL", ""),
    )
    reddit_client_id = _ask(
        "8. REDDIT_CLIENT_ID (только если есть OAuth app, Enter чтобы пропустить)",
        default=existing.get("REDDIT_CLIENT_ID", ""),
    )
    reddit_client_secret = existing.get("REDDIT_CLIENT_SECRET", "")
    reddit_username = existing.get("REDDIT_USERNAME", "")
    reddit_password = existing.get("REDDIT_PASSWORD", "")
    if reddit_client_id:
        reddit_client_secret = _ask("9. REDDIT_CLIENT_SECRET", default=reddit_client_secret)
        reddit_username = _ask("10. REDDIT_USERNAME", default=reddit_username)
        reddit_password = _ask("11. REDDIT_PASSWORD", default=reddit_password)

    updates = {
        "BOT_TOKEN": bot_token,
        "ALLOWED_USER_IDS": allowed_ids,
        "LLM_PROVIDER": llm_provider,
        "LLM_API_KEY": llm_api_key,
        "LLM_MODEL": llm_model,
        "LLM_BASE_URL": llm_base_url,
        "REDDIT_RSS_URL": reddit_rss_url,
        "REDDIT_CLIENT_ID": reddit_client_id,
        "REDDIT_CLIENT_SECRET": reddit_client_secret,
        "REDDIT_USERNAME": reddit_username,
        "REDDIT_PASSWORD": reddit_password,
    }
    env_path.write_text(apply_env_updates(base_text, updates), encoding="utf-8")
    print(f"\nГотово! Конфиг сохранён в {env_path}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive .env setup for Reddit Auto AI Bot")
    parser.add_argument("--check", action="store_true", help="Exit 0 if .env is configured, else 1")
    parser.add_argument("--force", action="store_true", help="Re-run setup even if .env is configured")
    args = parser.parse_args()

    if args.check:
        sys.exit(0 if is_env_configured() else 1)

    if not args.force and is_env_configured():
        return

    run_interactive_setup()


if __name__ == "__main__":
    main()
