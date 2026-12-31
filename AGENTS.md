# AGENTS.md

## Backend для перекладу

- Для **live translation** використовується **Qwen4-35B-A3B-Cyber-MLfix**
  (порт `10108`, launcher `C:\basalt090\start_basalt_qwen4.bat`).
- Фіксовані параметри живого Qwen4 (`10108`):
  - Launcher `C:\basalt090\start_basalt_qwen4.bat`: `--vision dynamic`, `--kv nvfp4`,
    `--max-context 262144`.
  - `llm` у конфігу: `model` = `Qwen4-35B-A3B-Cyber-MLfix`,
    `base_url` = `http://127.0.0.1:10108/v1`,
    `temperature` = `0.0`, `json_schema` = `true`,
    `extra_body` = `{"reasoning_effort": "none", "max_tokens": 4096}`,
    `timeout` = `900`.
  - Top-level: `batch_size` = `40`, `retries` = `2` (початкова спроба + один повтор).
  - `llm.retry_temperature` = `0.7`: повторні спроби після відхилення batch-gate виконуються
    з цією температурою, а payload рятунку містить `previous_uk` (відхилений текст).
  - `llm.retry_reasoning_effort` = `"low"`: ретрай піднімає `reasoning_effort` до `"low"`,
    якщо базовий `extra_body.reasoning_effort` = `"none"`.
- Gemma 4 26B A4B (`gemma4-un`, порт `10109`, launcher `start_basalt_10109.bat`) —
  **архівна/опційна** модель, не типова; роздумування вимкнено, відмови лікуються ретраєм
  із `note`; `max_tokens` обрізає рідкісні «втечі» генерації.
- **Nemo** (порт `10107`) для **live translation** не використовується.
- Інший backend допускається лише після явного рішення користувача.

## Backend для QA-судді (`qa_judge`, `pipeline.py qa`)

- **Спочатку хмарний Gemini** (`--backend gemini`: OpenAI-сумісний endpoint
  `https://generativelanguage.googleapis.com/v1beta/openai`, ключ із OpenCode credentials
  `google` у `~/.local/share/opencode/opencode.db` → змінна `LLM_API_KEY`, у файли й git не
  записувати). Квота є лише на flash-моделях (`gemini-3.5-flash` тощо); pro-моделі дають
  HTTP 429, `gemini-2.5-*` — 404.
- **Якщо квота Gemini вичерпана (HTTP 429 / quota) або немає ключа — локальний Qwen4**
  (`Qwen4-35B-A3B-Cyber-MLfix`, порт `10108`,
  `--backend local --profile <name>`: розділ `llm` профілю вже вказує на `10108`,
  reasoning `low`; тимчасові конфіги на іншу модель не створювати).
- `llm.judge_reasoning_effort` (типово `"low"`) — `reasoning_effort` для QA-судді; суддя
  не успадковує `extra_body.reasoning_effort` перекладача (`"none"`, ретрай `"low"`).
- Суддя отримує той самий контекст, що й перекладач (system prompt, lore/glossary, gender,
  interpolation-правила, `context`/`context_after`), плюс QA-override і рубрику; дефолт
  `rubric_version` — `v2`.
- Відповідь судді — компактна: об'єкт `verdicts` (ключі "0".."N-1": номер
  рядка батчу -> вердикт) + `details` лише для non-ok.
- Кеш вердиктів ключується `(key, uk_sha1, rubric_version, prompt_sha)`: `prompt_sha`
  покриває промпт судді/перекладача, глосарій, lore, `context_after`, правила
  роду/інтерполяцій і схему відповіді. Зміна глосарію/lore/промпта інвалідує старі вердикти;
  зміна `--backend` (gemini ↔ local) чи моделі — ні, записи різних моделей перевикористовуються
  (`--cached-models` лише звужує). Записи без `prompt_sha` вважаються застарілими.
- Суддя: статичний префікс промпта (рубрика/QA-override/статичні правила) перед
  динамічним lore/glossary; abort після `judge_consecutive_errors` (типово 3)
  мережевих помилок поспіль або одразу за добової квоти; мережева помилка не
  ділить батч; однакові `speaker`+`en`+`uk` оцінюються один раз; `--selective`
  судить лише знахідки сканерів + контрольну вибірку (`--control-sample`).
- Gemma/Nemo (порти `10109`/`10107`) та інші моделі для судді не використовуються.
- Після роботи на локальній Qwen4 повернути резидентну модель за загальним правилом
  (`start_basalt_10107.bat`).

## Правила проєкту

- Ніяких хардкодів абсолютних шляхів чи назв конкретної гри в логіці: усе, що залежить від
  тайтла, — у `config.json` / `profiles/<name>/config.json`, `glossary.json` та робочому
  `workspace` гри.
- Атомарний запис файлів у UTF-8 без BOM; ідемпотентність і збереження кешу.
- Оригінальні `.rpy`/`.rpa` гри не змінюються: патч живе лише в `game/tl/<lang>/`.
- Ручні виправлення — лише через `cache/manual.jsonl` (`import-review`/`apply`); не редагувати
  `tl/<lang>/*.rpy` напряму, `apply` єдине джерело правди.
- `player_address` у глосарії (`"informal"`/`"ти"`/`"ty"`) вмикає перевірку batch gate:
  narrator у оповіді звертається до гравця лише на «ти» («ви/вас/вам» — відхилення і ретрай);
  порожнє/відсутнє значення — перевірка вимкнена.
- Перед завершенням зміни: `python -m compileall -q renpy_tl qa` і
  `python -m unittest discover -s tests` мають бути зеленими; тести GPU-free, без запуску LLM.
- Нова команда/прапорець/поле конфігу — оновити `pipeline.py --help`, `README.md`,
  `PROJECT_GOAL.md`, `config.example.json` і додати GPU-free тест.
- Тимчасові конфіги `.config-pool-*.json` та інші `.config-*.json` видаляти після запуску;
  API-ключі не зберігати в git (лише `api_key_env`/`LLM_API_KEY`).
- Калібрування LLM-судді — `pipeline.py qa-calibrate` (GPU-free): вибірка
  `build/qa_gold_sample.tsv` (`--make-sample N` або `--strata major=100,minor=100,ok=100` —
  стратифікація за вердиктом судді, колонки `stratum`/`weight`), опційно `--judgements`
  (лише записи з актуальним `prompt_sha`, `--allow-stale` повертає старі), заповнені людиною
  `human_*` колонки → `--gold FILE` дає плутанину/F1/FP-FN, зважені метрики й постратний блок
  (`--out-json`).
- Batch gate (`renpy_tl/llm.py`) — детермінований і GPU-free: нові перевірки (співвідношення
  довжин, `do_not_translate`, `max_line_chars_rules`, гігієна пробілів `hygiene_text`)
  додавати сюди, не в LLM-судді; `context_after` у payload — лише довідковий контекст.
