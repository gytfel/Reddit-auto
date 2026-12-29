# Reddit Auto AI Bot (Telegram-ассистент для Reddit)

Отдельный приватный Telegram-бот на Python, который помогает продвигать проекты на Reddit без риска словить shadowban:
- **Посты по задаче (`✍️ Написать пост` или `/post <сабреддит> <задача>`):** перед генерацией читает реальные правила и популярные посты сабреддита, пишет живой пост без маркетинговой воды и присылает черновик на одобрение.
- **Поиск вопросов аудитории (`🔍 Сканировать треды` или `/scan`):** мониторит выбранные сабреддиты, отбирает релевантные обсуждения и готовит полезные комментарии.
- **Рерайт в 1 клик:** кнопки `🔄 Живее`, `✂️ Короче`, `🕊 Мягче (без рекламы)`.
- **Публикация по кнопке + антибан-лимит:** ничего не публикуется без вашего клика **«✅ Опубликовать на Reddit»**, а лимит `MAX_PUBLISHES_PER_DAY` (по умолчанию 3 за 24ч) защищает аккаунт от спам-фильтров.
- **Гибкое управление из Telegram:** добавляйте/удаляйте сабреддиты и редактируйте описание продукта прямо кнопками в боте.
- **Любая ИИ-модель:** Google Gemini (`aistudio.google.com/apikey`), OpenRouter, DeepSeek, Groq или OpenAI.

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
