# AGENTS.md

## Backend для перекладу

- Для **live translation** використовується **Gemma 4 26B A4B Ultra Uncensored** (`gemma4-un`,
  порт `10109`, launcher `C:\basalt090\start_basalt_10109.bat`).
- Фіксовані параметри живого Gemma 4 (`10109`):
  - Launcher `C:\basalt090\start_basalt_10109.bat`: **26B A4B**, `--kv fp8`,
    `--max-context 65465`, `--vram-reserve-mib 512`, `--grammar`.
  - `llm` у конфігу: `model` = `gemma4-un`, `base_url` = `http://127.0.0.1:10109/v1`,
    `temperature` = `0.3`, `json_schema` = `true`,
    `extra_body` = `{"enable_thinking": false, "max_tokens": 6144}`.
  - Top-level: `batch_size` = `40`, `retries` = `3`.
- Роздумування (budget 1024) вдвічі зменшує відмови валідатора, але вдвічі сповільнює:
  thinking вимкнено, відмови лікуються ретраєм із `note`.
- `max_tokens` обрізає рідкісні «втечі» генерації на ~60k токенів.
- **Nemo** (порт `10107`) для **live translation** не використовується.
- Інший backend допускається лише після явного рішення користувача.

## Backend для QA-судді (`qa_judge`, `pipeline.py qa`)

- **Спочатку хмарний Gemini** (`--backend gemini`: OpenAI-сумісний endpoint
  `https://generativelanguage.googleapis.com/v1beta/openai`, ключ із OpenCode credentials
  `google` у `~/.local/share/opencode/opencode.db` → змінна `LLM_API_KEY`, у файли й git не
  записувати). Квота є лише на flash-моделях (`gemini-3.5-flash` тощо); pro-моделі дають
  HTTP 429, `gemini-2.5-*` — 404.
- **Якщо квота Gemini вичерпана (HTTP 429 / quota) або немає ключа — локальна Gemma 4 26B**
  (`gemma4-un`, порт `10109`, launcher `C:\basalt090\start_basalt_10109.bat`,
  `--backend local --profile <name>`: розділ `llm` профілю вже вказує на `10109/gemma4-un`,
  тимчасові конфіги на іншу модель не створювати).
- Nemo (порт `10107`) та інші моделі для судді не використовуються.
- Після роботи на локальній Gemma повернути резидентну модель за загальним правилом
  (`start_basalt_10107.bat`).

## Правила проєкту

- Ніяких хардкодів абсолютних шляхів чи назв конкретної гри в логіці: усе, що залежить від
  тайтла, — у `config.json` / `profiles/<name>/config.json`, `glossary.json` та робочому
  `workspace` гри.
- Атомарний запис файлів у UTF-8 без BOM; ідемпотентність і збереження кешу.
- Оригінальні `.rpy`/`.rpa` гри не змінюються: патч живе лише в `game/tl/<lang>/`.
- Ручні виправлення — лише через `cache/manual.jsonl` (`import-review`/`apply`); не редагувати
  `tl/<lang>/*.rpy` напряму, `apply` єдине джерело правди.
- Перед завершенням зміни: `python -m compileall -q renpy_tl qa` і
  `python -m unittest discover -s tests` мають бути зеленими; тести GPU-free, без запуску LLM.
- Нова команда/прапорець/поле конфігу — оновити `pipeline.py --help`, `README.md`,
  `PROJECT_GOAL.md`, `config.example.json` і додати GPU-free тест.
- Тимчасові конфіги `.config-pool-*.json` та інші `.config-*.json` видаляти після запуску;
  API-ключі не зберігати в git (лише `api_key_env`/`LLM_API_KEY`).
