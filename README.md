# AI Promo & Reddit Bot (Мультиплатформенный ИИ-маркетолог в Telegram)

Приватный Telegram-бот на Python для органического продвижения своих проектов на 5 площадках с переключателем языка **🇷🇺 RU / 🇬🇧 EN**:
- **✨ Создать контент для любой площадки:**
  - 🎬 **Reels / Shorts / TikTok** — сценарий ролика 15–30 сек (хук, раскадровка по секундам, озвучка, хештеги);
  - ✈️ **Telegram-пост** — для своего канала или нативного посева;
  - 📰 **Статья (VC.ru / Habr / Dev.to)** — честный разбор-кейс без фейковых цифр;
  - 🐦 **X (Twitter) / Threads** — короткий build-in-public тред из 4–5 постов;
  - 🤖 **Reddit** — пост с учётом правил сабреддита, предзаполненной ссылкой и кнопкой `🧲 Нативный CTA`.
- **📅 План на неделю:** генерирует 7 конкретных идей продвижения под твой продукт и позволяет в 1 клик (`1️⃣`..`7️⃣`) развернуть любую идею в готовый пост/сценарий.
- **🌐 Переключатель `RU / EN` + перевод черновиков в 1 клик** (`🔄 Живее`, `✂️ Короче`, `🕊 Мягче`, `🌐 Перевести на RU/EN`).
- **💬 Ответ на пост + 🔍 Сканер Reddit:** ответы на треды и мониторинг через официальную RSS-ленту (`reddit.com/prefs/feeds/`) или OAuth API с антибан-лимитом.
- **Любая ИИ-модель:** Groq (бесплатно без карты, например `openai/gpt-oss-120b`), Google Gemini (`AIza...` / `AQ....`), OpenRouter, DeepSeek или OpenAI.

---

## Быстрый старт в терминале (Windows)

Самый простой способ — запустить скрипт в терминале (он сам проверит `.venv`, пошагово спросит `BOT_TOKEN`, `ALLOWED_USER_IDS`, `LLM_API_KEY` и запустит бота):
```powershell
cd C:\Users\Abram\.gemini\antigravity\scratch\reddit-auto-bot
.\start.ps1
```
*(или `.\start.bat` из обычной командной строки CMD / двойным кликом).*

Чтобы позже изменить настройки `.env` через мастер в терминале:
```powershell
.\.venv\Scripts\python.exe scripts\setup_env.py --force
```

Откройте бота в Telegram и нажмите `/start`.

---

## Перенос и запуск 24/7 на Linux VPS (Ubuntu / Debian)

### Вариант 1 — через терминал (`start.sh`) и `systemd`
```bash
git clone https://github.com/gytfel/Reddit-auto.git /opt/Reddit-auto
cd /opt/Reddit-auto
chmod +x start.sh
./start.sh
```
При первом запуске скрипт сам создаст `.venv`, поставит пакеты и спросит токены. После проверки (`Ctrl+C`) включите работу 24/7:
```bash
sudo cp deploy/reddit-auto-bot.service.example /etc/systemd/system/reddit-auto-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now reddit-auto-bot
sudo journalctl -u reddit-auto-bot -f
```

### Вариант 2 — через Docker Compose
```bash
cp .env.example .env && nano .env
docker compose up -d --build
docker compose logs -f
```

---

## Подключение автопубликации через официальный Reddit API
Даже без этих ключей бот уже умеет сканировать треды, читать правила и генерировать готовые черновики с кнопкой перехода на Reddit. Чтобы работала кнопка **«✅ Опубликовать на Reddit»** в 1 клик:
1. Зайдите на https://www.reddit.com/prefs/apps → нажмите **create another app**.
2. Выберите тип **script**, укажите любое имя и `redirect uri` (например `http://localhost:8080`).
3. Скопируйте данные в `.env`:
   ```env
   REDDIT_CLIENT_ID=...
   REDDIT_CLIENT_SECRET=...
   REDDIT_USERNAME=ваш_логин_reddit
   REDDIT_PASSWORD=ваш_пароль_reddit
   ```
4. Перезапустите `main.py`.

---

## Запуск автотестов
```powershell
.\.venv\Scripts\pytest.exe -v
```
