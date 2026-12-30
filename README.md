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
- `renpy_tl/manifest.py` — SHA-256 маніфест джерел і звіт змін;
- `renpy_tl/canonical.py` — детермінована canonical-таблиця персонажів;
- `renpy_tl/lore.py` — генерація `lore.json` (map-reduce по персонажах);
- `renpy_tl/lore_audit.py` — детермінований GPU-free аудит карток лора;
- `renpy_tl/validator.py` — валідація та lint;
- `renpy_tl/build.py` — шрифти й релізний ZIP;
- `renpy_tl/cli.py` — аргументи, профілі гри.

QA-модулі — у `qa/`; кореневі `qa_*.py` — лише wrappers для старих команд і імпортів.

## Швидкий старт для нової гри (7 кроків)

1. **Профіль гри.** Створіть окремий профіль (він ізолює `workspace`, `cache` і `build`):
   ```powershell
   & $py pipeline.py init-profile mygame   # повторний виклик зберігає наявні файли; --force перезаписує
   ```
   У `profiles/mygame/config.json` вкажіть `game_dir` (корінь інсталяції гри), `sdk_dir` (Ren'Py SDK),
   `unrpyc`, `llm.base_url`/`model`. `init-profile` уже прописує абсолютні шляхи спільних
   ресурсів проєкту (`renpy-sdk`, `tools/unrpyc-master/unrpyc.py`, `assets/fonts`).
   Поточний `config.json` у корені — такий самий приклад для однієї гри; для кількох ігор
   краще тримати кожну в `profiles/<name>/`. Далі всі команди — з `--profile mygame`.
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
   Шим `uk_terms.rpy` (відмінювання динамічних значень) лежить у `assets/tl/uk_terms.rpy`
   і копіюється в `tl/ukrainian/uk_terms.rpy` під час `build`/`validate`.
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
`--allow-partial` — але тоді `build` друкує `УВАГА: N рядків без перекладу — в архів піде англійський оригінал` і пише перелік `build/untranslated.tsv` (`file`, `key`, `en`); порожні `new` у ZIP замінюються англійським `old`. `--only "step1*"` перекладає вибрані файли.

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
- `llm.fallback_models` — список резервних моделей на рівні одного запиту: якщо основна модель
  віддала помилку, денну квоту або некоректну відповідь, `ask_llm` пробує наступну модель.
  Елемент — id моделі або об'єкт із полями `base_url`/`model`/`api_key`/`extra_body` тощо.
- Без `--allow-partial` збірка зупиняється на порожніх рядках.
- Лапки в тексті пайплайн екранує сам, а не ховає в плейсхолдери.
- Кеш у JSONL, а не SQLite: вбудований Python SDK може не мати sqlite3.
- QA-скрипти за замовчуванням пишуть звіти та кеш оцінок у `build/`, `cache/`, `logs/`;
  для профілів задавайте `--out`, а для `qa_judge.py` — `--cache`.

## Кеш: статус і причина інвалідації

Кеш (`cache/translations.jsonl`) прив'язаний до fingerprint — хешу входів перекладу: `glossary.json`,
`lore.json`, системного промпту, `llm` (`model`, `base_url`, `temperature`, `extra_body`,
`fallback_models`), `gender`, `replaceable`, `format` і `prompt_selection`. Будь-яка з цих змін
інвалідує старі записи кешу (вони лишаються у файлі під старим fp, а рядки перекладаються заново).

- `translate` на старті друкує `кеш: записів N, поточних M, застарілих K; причина інвалідації: …`
  (або `кеш: порожній`), а для файлу зі застарілими записами — `кеш <file>: застарілих N (fp M): причина: …`.
- `pipeline.py cache-status --profile <name> [--only MASK] [--out FILE]` — детальний статус:
  причини для кожного fp (напр. `глосарій (2400 → 2600 байт)`, `llm.model: model-a → model-b`,
  `lore.json: додано`, `формат кешу: 2 → 3`); `--out` пише TSV `file, fp, keys, reason`.
- Компактні метадані відбитків зберігаються в `cache/fingerprints.json` (для `system`/`glossary`/`lore`
  лише `sha256`+`len`, а не сирий текст). Значення `cache_fingerprint` для наявних входів не
  змінювалося, тож старий кеш не інвалідується від оновлення коду.

## Помилки й попередження `validate`
`validate` (і `build`) розрізняє два рівні:
- **помилки** — зламаний тег/синтаксис `.rpy` (лапки, `[...]`, `{...}`, `{ukg=...}`,
  втрачені/зайві змінні, порядок і гілки умовних тегів, lint): будь-яка помилка **зупиняє build**
  (exit 1);
- **попередження** — евристики роду (слеш/дужки замість `{ukg=...}`, форма без `{ukg=...}`,
  «ви» замість «ти» до гравця) та `speaker_gender` у QA-сканері: вони можуть хибно
  спрацьовувати, тому лише друкуються як `ПОПЕРЕДЖЕННЯ:` і **не** зупиняють build.
  Попередження в рядках з `manual.jsonl` не перевіряються (ручні правки — свідомі).

Для перевірених винятків (підтверджена хибна знахідка) додайте ключ рядка у
`warning_allowlist` конфігурації/профілю:
```json
"warning_allowlist": ["d21a172_debeb5c9:0:9dc8ba5dc444"]
```
Ключі з цього списку не потрапляють ні в `validate`-попередження, ні в `speaker_gender` QA-сканера.

## Одна команда `qa`
```powershell
& $py pipeline.py qa --profile mygame          # scan -> technical -> judge -> repair
& $py pipeline.py qa --profile mygame --apply  # додатково застосувати прийняті правки repair
```
Послідовно запускає `qa_scan`, `qa_technical`, `qa_judge` і `qa_repair`, пише один
зведений звіт `build/qa_report.json` (або шлях із `--out`) зі станами етапів, знахідками
та виправленнями. Перевірки `qa_scan`/`qa_technical`, що описують одну й ту саму проблему
(теги/гілки, довжина, росіянізми), об'єднуються в одну знахідку з переліком джерел
(`sources`/`categories`); `--backend`, `--models`, `--cached-models`, `--verdicts`,
`--dry-run`, `--generate` передаються відповідним QA-модулям.

Суддя (`qa_judge` / етап `judge` у `qa`) спершу йде на хмарний **Gemini**
(`--backend gemini`, OpenAI-сумісний endpoint `generativelanguage.googleapis.com/v1beta/openai`,
ключ `google` із OpenCode credentials → `LLM_API_KEY`; квотовані лише flash-моделі на кшталт
`gemini-3.5-flash`). Якщо квота вичерпана (HTTP 429/quota) або ключа немає — запасний варіант:
локальна **Gemma 4 26B** (`gemma4-un`, `127.0.0.1:10109`, з розділу `llm` профілю).
Nemo (10107) та інші моделі для судді не використовуються.

Перевірка глосарію (`QA-05`) бере з `glossary.terms` лише сам термін без нотатки в дужках
(`Зета (місто-держава)` → `Зета`) і приймає обмежений набір українських відмінкових закінчень
(`Старому Каїрі`, `Згнилими`). Похідні слова (`рейдерське`, `мутантський`) і чергування
голосних (`дім` → `домі`) лишаються попередженнями-кандидатами на вичитку.

## Пам'ять перекладів після оновлення гри
Ключ рядка залежить від блоку, позиції та тексту, тому після оновлення гри зсунуті репліки
отримують нові ключі. `translate` додатково тримає пам'ять за парою «мовець + оригінал»:
старі переклади з `tl/<lang>/*.rpy`, `manual.jsonl` і `cache/translation_memory.jsonl`.
Для нового порожнього рядка з такою парою переклад лише пропонується в `build/tm_review.tsv`
(`status=review`, номер нового ключа та ключ-джерело), а сам рядок перекладає LLM.
`translate --apply-tm` записує такі пропозиції в `.rpy`/`cache` без LLM (без людської перевірки).
Пам'ять зберігається після кожного файлу. `--force` пам'ять не використовує.
Шлях пам'яті можна перевизначити полем `translation_memory` у конфігу (відносний шлях
резолвиться від теки профілю; типово `cache/translation_memory.jsonl`).

## Оновлення гри й маніфест джерел
Базовий маніфест SHA-256 створюється командою `pipeline.py manifest --update` (зберігається як
`cache/source_manifest.json`). Після оновлення гри виконайте цикл:
`extract --force` → `templates` → `translate --changed` → `validate` → `build` → `manifest --update`.
Прапорець `--changed` обмежує переклад лише доданими й зміненими `.rpy`/`.rpym`-джерелами;
`manifest` без прапорців пише детальний звіт `build/source_changes.tsv` зі статусами added/changed/removed.

## Звіт помилок `validate --report`
```powershell
& $py pipeline.py validate --report errors.tsv   # --profile mygame за потреби
# відредагуйте колонку uk у errors.tsv, потім:
& $py pipeline.py import-review errors.tsv      # або apply errors.tsv
```
`validate --report FILE` записує TSV з колонками `file`, `key`, `en`, `uk`, `reason`:
один рядок на кожен рядок `tl/<lang>` з помилкою перевірки (теги, змінні,
лапки, синтаксис тощо; попередження роду у звіт не потрапляють). Виправте `uk` і поверніть файл через звичайний `import-review` —
зайві колонки ігноруються. Lint-помилки звіту не потрапляють (вони без ключів).

## Виправлення й `apply` (одне джерело правди)
Ручні виправлення зберігайте лише в `cache/manual.jsonl` (у профілі — `profiles/<name>/cache/manual.jsonl`)
або передавайте TSV-файлом із колонками `key` і `uk` (опційно `file`). Не редагуйте `.rpy` напряму.
```powershell
& $py pipeline.py apply                       # застосувати manual.jsonl до workspace
& $py pipeline.py apply fixes.tsv             # імпортувати TSV у manual.jsonl і застосувати
& $py pipeline.py build --allow-partial       # validate + lint + тестова копія + ZIP
```
`apply` не потребує LLM: перевіряє рядки тими самими правилами, що й `import-review`,
дописує валідні записи в `manual.jsonl` (останній запис для ключа перемагає) і переписує
відповідні рядки в `workspace/game/tl/<lang>/*.rpy`. Повторний запуск ідемпотентний.
`build` далі збирає `build/game/tl/<lang>/`, оновлює `test_game_dir` (якщо задано) і ZIP.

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
робить map-факти → reduce-картку українською. Кожен map-факт зобов'язаний містити `quote` — дослівний
підрядок із рядків того самого мовця; факти без підтвердженої цитати відкидаються детерміновано
(лічильник `rejected_facts` у підсумку; `no_evidence` у звіті, якщо жоден факт не підтверджено).
Кеш чанків — `cache/lore_chunks.jsonl` (версія рубрики `lore-v2`, старі записи не використовуються)
(можна переривати), звіт — `build/lore_review.tsv` (`--out`). `--limit N` обмежує кількість
map-запитів, `--force` ігнорує кеш чанків, `--only` — маска файлів, `lore_min_lines`
(типово 20) відсікає дрібних персонажів. `lore` не входить у `all`.

### Канонічна таблиця персонажів
`pipeline.py canonical --profile mygame` сканує всі `.rpy` поза `tl/` і записує `cache/canonical.json`.
Команда також приймає `--config FILE` та `--force`; у виводі показує кількість named/generic/narrator-кодів.
Перед генерацією `lore` таблиця завантажується автоматично: імена й стать примусово застосовуються,
а generic-коди не надсилаються в LLM і отримують шаблонну картку без вигаданої біографії.

### Аудит карток лора
`pipeline.py lore-audit --profile mygame` перевіряє `lore.json` без LLM проти canonical-таблиці
і `glossary.json`, записує `build/lore_audit.tsv` (або шлях із `--out`) та друкує підсумок.
За замовчуванням команда повертає exit 0 навіть за наявності помилок; `--strict` повертає
exit 1 лише коли є помилки (`errors > 0`), інформаційні попередження не впливають на код.


## Тести
```powershell
python -m unittest discover -s tests -v
python tests/test_pipeline.py
```
Тести GPU-free, імпортують робочі модулі з кореня проєкту.

Смоук-тест: `python tools/smoke_test.py` — автономний GPU-free end-to-end запуск CLI pipeline.py на синтетичній міні-грі з фейковим LLM-сервером на 127.0.0.1. За потреби можна використати прапорці `--keep`, `--verbose` і `--no-unittest`.

## Backend для live translation
Для живих перекладів — **Gemma 4 26B A4B Ultra Uncensored** (`gemma4-un`, порт `10109`,
launcher `C:\basalt090\start_basalt_10109.bat`). Параметри `llm` уже прописані в
`config.example.json`. **Nemo** (порт `10107`) для живого перекладу не використовується;
інший backend — лише після явного рішення користувача.

Кожен запит до LLM друкує компактний рядок вимірювання
(`LLM gemma4-un: рядків 40 12.3 с prompt 3500 completion 900 73.2 ток/с спроб 1`) — токени беруться
з `usage` відповіді сервера, якщо він його повертає. Відповідь моделі — впорядкований масив рядків
`{"translations": ["…", "…"]}`, по одному на рядок `lines`; старі форми `{"id", "uk"}` парсер
ще приймає. Контракт запиту змінено, тому `CACHE_FORMAT = 3`: старі fingerprint стають застарілими,
але вже перекладені `tl/*.rpy` лишаються як є.

## Пул Gemini
`translate_gemini_pool.py` послідовно запускає `pipeline.py translate` для моделей із
`gemini_pool.models`. `gemini_pool.subprocess_timeout` — ліміт на дочірній запуск (типово 3600 с);
після таймауту пул переходить до наступної моделі. API-ключ передається через `LLM_API_KEY`,
у тимчасовий JSON — `llm.api_key_env`. Лог `logs/gemini_pool.log` з локальним timestamp.
