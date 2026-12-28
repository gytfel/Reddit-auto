# Reddit Auto AI Bot (Telegram-ассистент для Reddit)

Отдельный приватный Telegram-бот на Python, который помогает продвигать проекты на Reddit без риска словить shadowban:
- **Посты по задаче (`✍️ Написать пост` или `/post <сабреддит> <задача>`):** перед генерацией читает реальные правила и популярные посты сабреддита, пишет живой пост без маркетинговой воды и присылает черновик на одобрение.
- **Поиск вопросов аудитории (`🔍 Сканировать треды` или `/scan`):** мониторит выбранные сабреддиты, отбирает релевантные обсуждения и готовит полезные комментарии.
- **Рерайт в 1 клик:** кнопки `🔄 Живее`, `✂️ Короче`, `🕊 Мягче (без рекламы)`.
- **Публикация по кнопке + антибан-лимит:** ничего не публикуется без вашего клика **«✅ Опубликовать на Reddit»**, а лимит `MAX_PUBLISHES_PER_DAY` (по умолчанию 3 за 24ч) защищает аккаунт от спам-фильтров.
- **Гибкое управление из Telegram:** добавляйте/удаляйте сабреддиты и редактируйте описание продукта прямо кнопками в боте.
- **Любая ИИ-модель:** Google Gemini (`aistudio.google.com/apikey`), OpenRouter, DeepSeek, Groq или OpenAI.

---

## Быстрый старт (Windows PowerShell)

1. Установите зависимости (если ещё не создано `.venv`):
   ```powershell
   py -3.13 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Создайте `.env` из примера:
   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
3. Заполните в `.env`:
   - `BOT_TOKEN` — токен **отдельного** бота от `@BotFather`
   - `ALLOWED_USER_IDS` — ваш Telegram ID (узнать у `@userinfobot`)
   - `LLM_PROVIDER=gemini` и `LLM_API_KEY=...` (получить бесплатно на https://aistudio.google.com/apikey; либо `LLM_PROVIDER=openai_compatible` для OpenRouter / DeepSeek / Groq)
4. Запустите бота:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```
5. Откройте бота в Telegram и нажмите `/start`.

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
