# Українізатор для Ren'Py (en -> uk) — універсальний пайплайн

Автоматизований, відтворюваний пайплайн для перекладу візуальних новел на рушії **Ren'Py**
з англійської на українську мову через локальну OpenAI-сумісну LLM. Проєкт не прив'язаний
до конкретної гри: усе, що залежить від тайтла, зберігається в конфігу/профілі, глосарії
та в теці робочої гри.

## Структура коду

`pipeline.py` — CLI та імпортний фасад. Логіка в пакетах:
- `renpy_tl/common.py` — конфігурація й спільні утиліти;
- `renpy_tl/extract.py` — розпакування `.rpa`, декомпіляція `.rpyc`, шаблони, UI-сканування;
- `renpy_tl/parser.py` — парсинг Ren'Py і захист токенів;
- `renpy_tl/llm.py` — кеш, LLM, батч-переклад і відбір контексту лора;
- `renpy_tl/canonical.py` — детермінована canonical-таблиця персонажів;
- `renpy_tl/lore.py` — генерація `lore.json` (map-reduce по персонажах);
- `renpy_tl/validator.py` — валідація та lint;
- `renpy_tl/build.py` — шрифти й релізний ZIP;
- `renpy_tl/cli.py` — аргументи, профілі гри.

QA-модулі — у `qa/`; кореневі `qa_*.py` — лише wrappers для старих команд і імпортів.

## Швидкий старт для нової гри (7 кроків)

1. **Профіль гри.** Створіть окремий профіль (він ізолює `workspace`, `cache` і `build`):
   ```powershell
   & $py pipeline.py init-profile mygame
   ```
   У `profiles/mygame/config.json` вкажіть `game_dir` (корінь інсталяції гри), `sdk_dir` (Ren'Py SDK,
   за замовчуванням `renpy-sdk` у корені проєкту), `unrpyc`, `llm.base_url`/`model`.
   Поточний `config.json` у корені — такий самий приклад для однієї гри; для кількох ігор
   краще тримати кожну в `profiles/<name>/`. Увесь далі — з `--profile mygame`.
2. **Глосарій.** Заповніть `profiles/mygame/glossary.json` (або кореневий `glossary.json`):
   імена персонажів, власні назви, терміни, правила звертання «ти/ви», особливості сюжету.
   Схема — у `glossary.example.json`. Порожній `{}` теж валідний.
3. **Займенники й рід.** `replaceable` і `gender` за замовчуванням вимкнені.
   - Якщо в грі є вибір статі/займенників гравця: увімкніть `gender.enabled`, задайте
     `pronoun_variable` і `masculine_values`/`feminine_values` з її скриптів
     (`pipeline.py scan` покаже змінні в `[..]`).
   - `replaceable` — список змінних у `[..]`, які LLM може опускати/перебудовувати.
   - `system_extra` — додаткові правила для промпту (наприклад, правила звертання саме цієї гри).
4. **Чисті дані.** Для нової гри не переносьте `workspace/`, `cache/`, `build/`, `logs/`
   з іншої гри. Профіль створює власні порожні теки автоматично.
5. **UI і шрифти.** `ui_strings.rpy` і локалізовані PNG інтерфейсу — ручна робота під конкретний
   тайтл (вони живуть у `workspace/game/tl/ukrainian/`). Шрифти з `assets/fonts/` (Montserrat + OFL)
   універсальні; `keep_fonts` — маски шрифтів-іконок, які не можна замінювати;
   `ui_skip` — маски файлів, які не треба сканувати на UI-рядки.
6. **LLM backend.** За замовчуванням — Gemma 4 (`gemma4-un`, `http://127.0.0.1:10109/v1`,
   `temperature` 0.3, `enable_thinking: false`, `max_tokens: 6144`). Nemo (10107) для живого
   перекладу не використовується без явного рішення користувача.
7. **Перевірка.** `validate` + `lint` (у `build`) і `python -m unittest discover`.
   `test_game_dir` тримайте порожнім (або вкажіть окрему чисту копію гри), щоб не зіпсувати
   робочу інсталяцію.

## Підготовка (PowerShell, у теці проєкту)
1. `unrpyc` уже лежить у `tools/unrpyc-master/`. Якщо його немає:
   `git clone https://github.com/CensoredUsername/unrpyc tools/unrpyc-master`.
2. `Copy-Item config.example.json config.json` (якщо ще немає) і відредагуйте шляхи.
3. Заповніть `glossary.json` (або `profiles/<name>/glossary.json`).
4. `$py = "<REN'PY_SDK>\lib\py3-windows-x86_64\python.exe"` (вбудований Python з Ren'Py SDK).

## Робота
```powershell
& $py pipeline.py extract
& $py pipeline.py templates
& $py pipeline.py ui                        # рядки інтерфейсу поза шаблонами Ren'Py
& $py pipeline.py scan                      # обсяг і змінні [..]
& $py pipeline.py translate --limit 20      # короткий пробний прогін
& $py pipeline.py translate                 # решта; можна переривати
& $py pipeline.py build --allow-partial     # validate + lint + zip
```
Для профілю додавайте `--profile mygame` до кожної команди.

`all` = extract, templates, ui, translate, build. Якщо `translate` завершився з кодом 2 через
невдалі рядки, `all` усе одно виконує `build`; для збірки з порожніми рядками потрібен
`--allow-partial`. `--only "step1*"` перекладає вибрані файли.

## Релізний ZIP
- У корені архіву — тека `game/` з `game/tl/<lang>/...` (переклади, `fonts.rpy`, `init_lang.rpy`,
  шрифти й `OFL.txt`).
- Якщо в конфігу задано `release_readme` (шлях до markdown-файлу, у профілі — `release_README.md`),
  цей файл додається в корінь архіву як `README.md`. Порожнє значення — архів лише з `game/`.
- `init-profile` створює шаблон `release_README.md` українською — відредагуйте його під гру.

## Що варто знати
- Ручні правки в `.rpy` не перезаписуються. `--force` дозволений лише з `--only` і замінює
  переклади лише у вибраних файлах.
- `replaceable` задає імена змінних у квадратних дужках, які модель може опустити та граматично перебудувати.
- `gender.enabled` вмикає форми `{ukg=чол|жін|нейтр}`; для гри без вибору гендера — `false`.
- Зміни глосарія, промпту або моделі не перезаписують уже заповнені рядки. Для порожніх рядків
  кеш інвалідується автоматично; для готових — `--force` з `--only`.
- Ren'Py SDK та `unrpyc` мають timeout `renpy_timeout` (типово 1800 с); stdin закритий.
- Кеш: `cache/translations.jsonl` (у профілі — `profiles/<name>/cache/translations.jsonl`).
- Без `--allow-partial` збірка зупиняється на порожніх рядках.
- Лапки в тексті пайплайн екранує сам, а не ховає в плейсхолдери.
- Кеш у JSONL, а не SQLite: вбудований Python SDK може не мати sqlite3.
- QA-скрипти за замовчуванням пишуть звіти та кеш оцінок у `build/`, `cache/`, `logs/`;
  для профілів задавайте `--out`, а для `qa_judge.py` — `--cache`.

## Етап `ui`
Запускається після `templates`. Переглядає `.rpy`, `.rpym`, `*_ren.py` у `workspace/game` (крім `tl/`):
- `_()`, `__()`, тексти в screen, `Notify`, `Confirm`, `Character` тощо додає в
  `tl/<lang>/ui_strings.rpy` з порожнім `new`;
- сумнівні рядки (зокрема `_p()`) пише в `build/ui_review.tsv`; поставте `1` у колонці `take`
  і виконайте `pipeline.py ui build/ui_review.tsv`;
- JSON, TXT, CSV тощо лише перелічує в `build/ui_data_files.txt`.

Рядки з `.format()` або `+` потрапляють у `build/ui_blocked.tsv`: через `old/new` вони не перекладаються.
Маски файлів у `ui_skip`. Рядки, що вже є в `tl`, не дублюються. Текст на картинках етап не бачить.

## Лор персонажів і правила оповіді (lore.json)
Профіль може мати порожній/відсутній `lore.json` — тоді працює старий режим: у промпт
додається весь `glossary.json`. Якщо `lore.json` є (шлях — `lore` у конфігу або
`lore.json` поруч із глосарієм), промпт збирається **вибірково** під кожен батч:
- завжди `style`, `address`, `player.rule`, `story`;
- `characters` — лише персонажі, чиї коди є серед `speaker` рядків/контексту батчу
  (ключі `"Z, Zt, Zw"` розбиваються по комах; запис із `lore.json` перекриває глосарій);
- `terms` — лише терміни, чий EN-ключ (альтернатива через `/`) зустрівся в `en` батчу;
- `narration` — лише якщо в батчі є рядки з `speaker` `narrator` або порожнім;
- `files[rel].summary` — конспект поточного файлу, якщо заданий.

Схема `lore.json`:
```json
{
  "story": "Короткий опис світу/сюжету (необов'язково).",
  "narration": "Правила перекладу оповіді (необов'язково; пріоритет над glossary.narration).",
  "files": {"scripts/day7.rpy": {"summary": "Події цього файлу в 2-3 реченнях."}},
  "characters": {
    "Z, Zt, Zw, Yz": {
      "uk": "Затон", "title": "Слідопит пустелі", "gender": "чоловіча",
      "role": "гравець, голова Дому", "relations": "чоловік Захри",
      "address_to": "до своїх — «ти»", "voice": "перша особа, спокійний",
      "notes": "Zt — думки, Zw — пошепки", "source": "auto"
    }
  }
}
```
Запис із `"manual": true` ніколи не перезаписується генератором.

Генерація лора (потребує LLM):
```powershell
& $py pipeline.py lore --profile mygame
```
Детерміновано збирає репліки кожного мовця (без `narrator`/`UI`; групує варіанти за ключами
глосарію/`lore.json`), ріже їх на чанки (`lore_chunk_lines` 80, `lore_chunk_chars` 9000),
робить map-факти → reduce-картку українською. Кеш чанків — `cache/lore_chunks.jsonl`
(можна переривати), звіт — `build/lore_review.tsv` (`--out`). `--limit N` обмежує кількість
map-запитів, `--force` ігнорує кеш чанків, `--only` — маска файлів, `lore_min_lines`
(типово 20) відсікає дрібних персонажів. `lore` не входить у `all`.

### Канонічна таблиця персонажів
`pipeline.py canonical --profile mygame` сканує всі `.rpy` поза `tl/` і записує `cache/canonical.json`.
Команда також приймає `--config FILE` та `--force`; у виводі показує кількість named/generic/narrator-кодів.
Перед генерацією `lore` таблиця завантажується автоматично: імена й стать примусово застосовуються,
а generic-коди не надсилаються в LLM і отримують шаблонну картку без вигаданої біографії.

## Тести
```powershell
python -m unittest discover -s tests -v
python tests/test_pipeline.py
```
Тести GPU-free, імпортують робочі модулі з кореня проєкту.

## Backend для live translation
Для живих перекладів — **Gemma 4 26B A4B Ultra Uncensored** (`gemma4-un`, порт `10109`,
launcher `C:\basalt090\start_basalt_10109.bat`). Параметри `llm` уже прописані в
`config.example.json`. **Nemo** (порт `10107`) для живого перекладу не використовується;
інший backend — лише після явного рішення користувача.

## Пул Gemini
`translate_gemini_pool.py` послідовно запускає `pipeline.py translate` для моделей із
`gemini_pool.models`. `gemini_pool.subprocess_timeout` — ліміт на дочірній запуск (типово 3600 с);
після таймауту пул переходить до наступної моделі. API-ключ передається через `LLM_API_KEY`,
у тимчасовий JSON — `llm.api_key_env`. Лог `logs/gemini_pool.log` з локальним timestamp.
