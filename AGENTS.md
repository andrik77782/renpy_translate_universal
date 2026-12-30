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

## Правила проєкту

- Ніяких хардкодів абсолютних шляхів чи назв конкретної гри в логіці: усе, що залежить від
  тайтла, — у `config.json` / `profiles/<name>/config.json`, `glossary.json` та робочому
  `workspace` гри.
- Атомарний запис файлів у UTF-8 без BOM; ідемпотентність і збереження кешу.
- Оригінальні `.rpy`/`.rpa` гри не змінюються: патч живе лише в `game/tl/<lang>/`.
