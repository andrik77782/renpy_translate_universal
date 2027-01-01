# PROJECT_GOAL.md — Універсальний Ren'Py Ukrainian Localization Pipeline

## 1. Ціль проєкту (Core Objective)
Автоматизований, відтворюваний Python-пайплайн для перекладу візуальних новел на рушії
**Ren'Py** з англійської на українську (`en` -> `uk`) через локальну LLM
(OpenAI-сумісний API). Пайплайн універсальний: будь-яка гра Ren'Py налаштовується через
конфіг/профіль, глосарій і робочий `workspace`, без зміни коду.

**Кінцевий артефакт (Deliverable):**
`.zip`-архів із текою `game/` у корені:
```text
README.md          # (опційно) інструкція з умови release_readme у конфігу
game/
└── tl/
    └── ukrainian/
        ├── *.rpy          # Перекладені діалоги й інтерфейс
        ├── fonts.rpy      # Підміна шрифтів на кириличні
        ├── init_lang.rpy  # Автозапуск української мови
        └── fonts/         # Кириличні .ttf/.otf та ліцензія OFL
```
Користувач розпаковує архів і копіює теку `game/` у корінь гри без зміни оригінальних
`.rpa`/`.rpy`.

## 2. Середовище та інструменти
- **ОС:** Windows (PowerShell).
- **Python:** вбудований Python із Ren'Py SDK (`<REN'PY_SDK>\lib\py3-windows-x86_64\python.exe`).
- **Цільова гра:** будь-яка Ren'Py-гра (ресурси можуть бути в `.rpa`, скрипти в `.rpyc`).
- **LLM Backend:** локальний OpenAI-сумісний сервер (типово Qwen4, `http://127.0.0.1:10108/v1`).

## 3. Архітектура пайплайну

### Етап 1: Ізоляція та розпакування
- Робота лише в окремій копії (`workspace/`), чиста інсталяція гри не змінюється.
- Розпакування `.rpa` (RPA-2.0/RPA-3.0, ключ із заголовка архіву, захист від path traversal).
- Декомпіляція `.rpyc` без `.rpy` через `unrpyc`.
- `extract --force` очищає `workspace/game` крім `tl/`; ручні переклади лишаються.
- Маніфест SHA-256 джерел зберігається в `cache/source_manifest.json`; цикл оновлення гри:
  `extract --force` → `templates` → `ui` → `manifest` (звіт) → `translate --changed` →
  `validate` → `build` → `manifest --update`. `translate --changed` перекладає додані й змінені
  джерела, а також `ui_strings.rpy` із новими/неперекладеними рядками.
- Невалідні рядки `translate` (exit 2) у режимі `all` не переривають ланцюжок.

### Етап 2: Генерація шаблонів (`tl/<lang>`)
- Ren'Py SDK генерує офіційну структуру файлів у `workspace/game/tl/<lang>/`.
- Підтримка `--only` для поетапного перекладу.

### Етап 3: Парсер та захист синтаксису
- Діалогові блоки `# character "..."` + `character ""` та блоки `translate <lang> strings:` (`old`/`new`).
- Плейсхолдери для інтерполяцій `[...]`, тегів `{...}`, escape-послідовностей.
- Фільтр неперекладних рядків (шляхи, змінні, числа, технічні ідентифікатори).

### Етап 4: Контекстний батч-переклад
- Батчі з порядком діалогу (10–40 рядків), JSON-схема `id -> uk` з перевіркою кількості.
- **Спільний банк перекладів** (`translation_bank`, команда `bank`/`bank --update`):
  JSONL мінімальних записів `{"en", "uk", "gender"}` без прив'язки до гри; зливання
  з `manual.jsonl` (перемагає) + заповнених `tl/*.rpy`, евристичний пропуск пар із
  власними назвами, атомарний відсортований запис (UTF-8 без BOM, LF), ідемпотентність.
  `translate` (без `--force`) використовує точні збіги(en→uk; рід мовця має
  збігатися, інакше лише пропозиція в `tm_review.tsv`; `--apply-tm` застосовує)
  і few-shot-блок прикладів (`bank_few_shot`/`bank_few_shot_min_score`/
  `bank_few_shot_max_chars`); хеш банку входить у fingerprint кешу.
  Джерело засівання банку офіційними UI-рядками рушія — `tools/renpy_ui_bank.py`
  (`renpy/renpy`, MIT; лише нові ключі, наявні записи профілю мають пріоритет);
  скрипт також пише `renpy_ui_bank_keys.txt` (ключі офіційних пар — виняток із фільтра).
  Фільтр банку (`translation_bank_filter`, типово вимкнено): `bank --update`
  пропускає довгі пари (лічильник `фільтр`), `bank --prune [--report FILE]` видаляє
  наявні довгі рядки; лишаються офіційні ключі, рядки ≤ `max_words` (типово 8) та
  opener-рядки ≤ `opener_max_words` (типово 14); повторний prune ідемпотентний.
  Вердикти вичитки банку застосовує `tools/bank_review_apply.py` (детерміновано:
  перевірка `line_hard_errors` для всіх знайдених дублікатів, ідемпотентний
  `unchanged`; TSV-звіт `id/en/type/status/reason/rows`).
- `glossary.json` (персонажі, терміни, стиль, звертання), опційно `system_extra`.
- `glossary.player_address: "informal"` (або `"ти"`/`"ty"`) — оповідь (narrator) має
  звертатися до гравця на «ти»; формальне «ви/вас/вам» в перекладі — помилка batch gate
  (ретрай із `note`), порожнє/відсутнє значення перевірку вимикає.
- `glossary.address_informal_speakers` (список кодів мовців) — для цих мовців формальне
  «ви/вас/вам/ваш*» у рядку з однинним «you» у джерелі (без плюральних маркерів) — помилка
  batch gate (ретрай із `note`); порожній/відсутній список перевірку вимикає.
- Детермінований **batch gate** у `translate_batch` перевіряє кожного кандидата до запису в кеш:
  синтаксис/теги, граматику плейсхолдерів `[persistent.x]` (у межах 3 токенів перед ними
  не стають відмінювані прикметники/займенники чи прийменники — розділювачі тире/коми/
  дужки та теги `{...}` ігноруються; після них — відмінюваний відносний займенник
  «яку/який/…», «що його/що її»; правило в промпт додається автоматично за
  `glossary.interpolations`), заборонені відповідники `glossary.forbidden_uk`, рід мовця
  (`speaker_gender`), змішані кирилично-латинські токени, розбиті літери, `max_line_chars`
  (пер-файлові ліміти `max_line_chars_rules` перекривають глобальний), порожні/незмінені
  переклади, співвідношення довжин `max_length_ratio`/`min_length_ratio`
  (`length_ratio_min_chars`) та `glossary.do_not_translate`. Kandidat перед gate проходить
  `hygiene_text` (прибирає зайві пробіли поза тегами/плейсхолдерами).
  Кандидат і кеш-хіт проходять `draft_gate_errors`, який також відхиляє транслітерації
  вигуків (цілі слова й дефісні форми, крім «Хм»/«М-м»/«мм»), розширений список
  росіянізмів і англійські залишки латин-гейтом (2-літерні токени поза джерелом і часті
  англійські слова зі списку `ENGLISH_COMMON_WORDS`; URL-и та теги `{a=…}` ігноруються,
  `do_not_translate` — виняток) та невідомі слова за hunspell-словником `uk_UA`
  (`renpy_tl/spellcheck.py`, опційний `spylls`; вимкнено без `spellcheck.enabled`/словника/
  `spylls`; whitelist — glossary/lore/canonical, `allow_words`/`allow_stems`, теги/URL/
  `*...*`/латиниця/імена з великої літери всередині речення ігноруються); відповідь
  перекладача — об'єкт `{"translations": {"0": …}}` за `id` рядків (анти-зсув).
  Невалідний рядок іде в повтор із причиною в `note` і полем `previous_uk` (відхилений текст —
  щоб модель не повторювала ту саму конструкцію), у кеш/результат не потрапляє.
  Кеш-хіт теж проходить `draft_gate_errors`: застарілі під нові правила записи кешу
  ігноруються й перекладаються заново.
- `config.context_after` (типово 0) — до payload `translate_batch` додаються наступні N
  рядків після батчу (`context_after`, довідка, НЕ перекладаються); передаються в `ask_llm`
  і при рекурсивному спліті.
- `config.translate_workers` (типово 1) — кількість паралельних партій `translate` у межах файлу.
- Спроби: `retries` = 2 (початкова + один повтор); повторні спроби виконуються з
  `llm.retry_temperature` (за замовчуванням 0.7) для розмаїття формулювань; для
  reasoning-моделей (`extra_body.reasoning_effort`) повтор additionally передає
  `reasoning_effort` (явно `llm.retry_reasoning_effort`, інакше авто `"low"`; без
  `reasoning_effort` у конфігу — не передається, Gemma-сумісність). Після вичерпання
  спроб рядок позначається
  неперекладеним (`""` у `tl/<lang>/*.rpy`; ручні правки `manual.jsonl` не затираються), а
  `translate` пише `build/translation_failures.tsv` (`file/key/line/speaker/en/reason`) і
  `build/translation_failures_keys.txt` — ключі для повтору `translate --keys` іншою моделлю.
- `replaceable` (змінні, які можна перебудовувати) і `gender` (`{ukg=...}` для статі гравця) — за потреби гри.
- Кеш `cache/translations.jsonl` (JSONL, відновлення після переривання).
- Статус кешу й причина інвалідації fingerprint видимі: `translate` друкує зведення, `pipeline.py cache-status`
  дає деталі, метадані fp — у `cache/fingerprints.json` (компактні sha256+len).
- Вибірковий контекст із `lore.json` (персонажі/терміни/оповідь/конспект файлу під батч);
  без `lore.json` — весь `glossary.json`, fingerprint не змінюється.
- Пам'ять перекладів `cache/translation_memory.jsonl` (шлях можна перевизначити полем
  `translation_memory`) за парою «мовець + оригінал» для зсунутих рядків після оновлення гри
  (позначка `build/tm_review.tsv`). За замовчуванням збіг лише пропонується в `tm_review.tsv`,
  а рядок перекладає LLM; `translate --apply-tm` записує такі пропозиції в `.rpy`/кеш без LLM
  і без людської перевірки. Пам'ять зберігається після кожного файлу.
- `llm.fallback_models` — резервні моделі на рівні одного запиту (інша модель/endpoint).
- `translate --keys FILE` перекладає лише вибрані ключі.
- Вбудований **quality-loop** (опційний, `quality_loop.enabled: false` за замовчуванням):
  після завершення рядків файлу `translate` у тому самому прогоні оцінює щойно
  перекладені рядки QA-суддею (той самий промпт/рубрика/схема, що в `qa_judge`; вердикти
  у `cache/qa_judgements.jsonl` поруч із кешем перекладу, спільний з `qa`), редактор
  переписує не-ok рядки з коментарями судді (пакети по `batch_lines`, `temperature` і
  `judge_reasoning_effort` із `quality_loop`), кандидат приймається лише якщо проходить
  `draft_gate_errors`; цикл до `max_rounds` раундів або доки частка `ok` ≥ `min_ok`,
  після чого друкується `quality: ok <N>/<M> (<pct>%) після <r> раунд(ів) (на вході <p0>%)`.
  Помилка транспорту/квоти не валить переклад (лог + зупинка циклу для файлу).
  `quality_loop.include_manual: true` додає manual-рядки файлу, а прийнятий варіант
  записується в `manual.jsonl` новим рядком (як `import-review`);
  `quality_loop.include_cache_hits: true` додає решту рядків файлу (прийняті варіанти —
  у кеш перекладів, не в `manual.jsonl`). `quality_loop.editor_max_tokens` (типово
  16384) і `quality_loop.judge_max_tokens` (типово 0 = як раніше) переважають
  `max_tokens` лише в запитах редактора/судді (cfg/fingerprint не змінюються);
  невалідний JSON редактора на пакеті ділиться навпіл (рекурсивно до 1 рядка),
  одиночний рядок із `edit_retries` (типово 1) невдачами пропускається — цикл триває.

### Етап 5: Кирилізація шрифтів і автозапуск мови
- Шрифти з `fonts_dir` (типово `assets/fonts`, Montserrat + `OFL.txt`) копіюються в
  `tl/<lang>/fonts/`; генеруються `fonts.rpy` та `init_lang.rpy`.
- `keep_fonts` — маски шрифтів-іконок, яких заміна не торкається.
- `fonts.enabled = false` — вимкнути підміну шрифтів.
- Шим відмінювання `assets/tl/uk_terms.rpy` лежить у репозиторії. Поле конфігу `uk_terms`
  вмикає його копіювання в `tl/ukrainian/uk_terms.rpy` під час `build`/`validate`; без поля файл не копіюється.

### Етап 6: Валідація та збірка
- Перевірка лапок, дужок `{}`/`[]`, плейсхолдерів, `{ukg=...}`, неперекладених рядків.
- Помилки (зламаний синтаксис/теги) зупиняють `build`; евристики роду — лише попередження
  (не блокують `build`); перевірені винятки — список ключів `warning_allowlist` у конфігу.
- `lint` через Ren'Py SDK; `validate` виявляє зламані лапки й `\` у кінці рядка та викликає
  `lint --error-code`.
- `validate --report FILE` вивантажує TSV помилок (`file`, `key`, `en`, `uk`, `reason`)
  для `import-review`/`apply`.
- Ручні правки — лише через `cache/manual.jsonl`/`apply` (одне джерело правди, без LLM);
  `apply` відмовляється змінювати файл із зламаними рядками.
- У TSV для багаторядкових рядків `uk` містить літеральний `\n` (як у джерелі Ren'Py), а не
  справжній перенос; кількість тегів/плейсхолдерів/`\n` має збігатися з джерелом.
- Звуки дій у зірочках уніфіковані: `*slurp*` → `*хлюп*` (`*хлюпання*`), `*gulp*` → `*ковток*`,
  `*cough*` → `*кашель*`, `*sniff*` → `*принюхується*`, `*sucking*` → `*смокче*`; кальки
  сьорб/сльорп/глут/чмок/чавкає/сплеск/кашляє/хлюпає/ковтає заборонені.
- Кожен `major` судді перевіряти вручну перед застосуванням `suggested_uk`.
- Одна команда `qa` (`qa_scan` → `qa_technical` → `qa_judge` → `qa_repair`) з єдиним
  звітом `build/qa_report.json` і дедуплікацією перетинних знахідок.
- `qa-calibrate` (GPU-free, без LLM) калібрує LLM-судді за людськими оцінками:
  `--make-sample N` робить рівномірну вибірку `build/qa_gold_sample.tsv`, а
  `--strata major=100,minor=100,ok=100[,unjudged=N]` — стратифіковану за вердиктом
  судді (квоти; рядки без актуального вердикту → `unjudged`; у TSV колонки `stratum`
  і `weight = частка страти в популяції / вибірка`). `--judgements FILE` передзаповнює
  колонки судді й будує страти, враховуючи лише записи з актуальним `prompt_sha`
  (та сама ідентичність кешу, що в `qa_judge`; `--allow-stale` — брати всі).
  Заповнені `human_*` колонки → `--gold FILE` дає плутанину 3×3, per-class/macro F1,
  бінарні метрики `major` (FP/FN) і agreement %, а для стратифікованого TSV ще
  зважені метрики (`weighted`) і постратний блок `strata` (precision судді по major
  у страті major, FN-частка в решті страт); `--out-json` пише все це в JSON.
- Атомарна збірка ZIP: корінь `game/` + опційний `README.md` з `release_readme`.
- Опційне копіювання в `test_game_dir` (окрема чиста копія гри).

### 3.1. Структура Python-коду
- `pipeline.py` — сумісний CLI та імпортний фасад.
- Пакети: `renpy_tl/common.py`, `extract.py`, `parser.py`, `llm.py`, `manifest.py`,
  `canonical.py`, `lore.py`, `lore_audit.py`, `validator.py`, `build.py`, `qa.py`, `cli.py`.
- Команди CLI: `extract`, `templates`, `ui`, `scan`, `canonical`, `lore`, `lore-audit`,
  `translate`, `manifest`, `cache-status`, `validate`, `build`, `review`, `import-review`,
  `apply`, `qa`, `qa-calibrate`, `all`, `init-profile`.
- QA-сканер, суддя, ремонт і технічні перевірки — у `qa/`; кореневі `qa_*.py` — wrappers.
- Регресія: `python -m unittest discover -s tests` (GPU-free).

### 3.2. Профілі гри
- `pipeline.py init-profile <name>` створює `profiles/<name>/` з `config.json`, `glossary.json`,
  `release_README.md` і `README.md`; `workspace`, `cache`, `build` резолвляться відносно профілю.
  Повторний виклик зберігає наявні файли; `--force` перезаписує.
- Спільні ресурси (`sdk_dir`, `unrpyc`, `fonts_dir`) `init-profile` записує абсолютними шляхами
  до кореня проєкту.

## 4. Суворі правила
1. Оригінальні `.rpy`/`.rpa` гри не змінюються — патч лише в `game/tl/<lang>/`.
2. Жодного хардкоду абсолютних шляхів чи назв конкретної гри в логіці — усе в конфігу.
3. Ідемпотентність: повторний запуск не перезаписує кешовані/ручні переклади без `--force`.
4. Атомарний запис файлів у UTF-8 без BOM.
5. Чистий Python 3.9+ (stdlib + мінімум залежностей): `urllib.request`, `json`, `re`, `pathlib`.

## 5. Критерії готовності (Definition of Done)
- [x] `init-profile` створює ізольований профіль без ігрових деталей.
- [x] `extract` розпаковує `.rpa`/`.rpyc` і генерує `tl/<lang>` без ручного втручання.
- [x] Парсер захищає всі `[...]`, `{...}` і `{ukg=...}`.
- [x] LLM перекладає батчі за глосарієм і зберігає прогрес у кеш.
- [x] `validate` + `lint` проходять без синтаксичних помилок.
- [x] `fonts.rpy` і `init_lang.rpy` підміняють шрифти й вмикають українську автоматично.
- [x] Релізний ZIP містить `game/` і опційний `README.md` (за `release_readme`), шрифти з `OFL.txt`.
- [x] `manifest --update`/`translate --changed` і `build/source_changes.tsv` працюють після оновлення гри.
- [x] `canonical` будує таблицю персонажів; `lore` генерує `lore.json` (факти з дослівними цитатами),
  `lore-audit --strict` перевіряє його без LLM, generic-коди не йдуть у LLM.
- [x] `pipeline.py qa` об'єднує QA-модулі в один звіт; `apply` застосовує `manual.jsonl` без LLM.
- [x] `cache-status` і `cache/fingerprints.json` показують причини інвалідації кешу.
- [x] Детермінований batch gate кандидатів перекладу (інтерполяції, заборонені відповідники, рід мовця, довжина рядка) — GPU-free, без LLM-судді.
- [x] Відповідь перекладача — об'єкт за `id` рядків (анти-зсув); `draft_gate_errors` відхиляє транслітерації вигуків (цілі/дефісні) та розширені росіянізми; `forbidden_uk` працює в gate; кеш-хіти теж проходять gate.
- [x] `validate` розрізняє помилки й попередження (`warning_allowlist`); `--report` дає TSV для виправлень.
- [x] Пам'ять перекладів, `llm.fallback_models` і `translate --keys` працюють.
- [x] Опційний hunspell-гейт слів (`spellcheck`, словник `assets/hunspell/uk_UA` + `spylls`) відхиляє вигадані слова в `draft_gate_errors` і дає `unknown_word`-попередження в `qa_scan`.
- [x] Вбудований quality-loop у `translate` (`quality_loop.enabled`, типово false): суддя (спільний кеш вердиктів з `qa`) → редактор → переоцінка до `min_ok`; кандидат приймається лише через `draft_gate_errors`; GPU-free тести покривають цикл.
- [x] Спільний банк перекладів (`translation_bank`, `bank`/`bank --update`): зливання manual+tl з пропуском власних назв, точні збіги en→uk у `translate` (з перевіркою роду та `--apply-tm`) і few-shot-блок прикладів; хеш банку входить у fingerprint кешу; GPU-free тести покривають банк.
- [x] `python -m unittest discover -s tests` проходить (GPU-free).

## 6. Configuration profiles
- Постійні профілі зберігаються в `profiles/<name>/config.json` або `profiles/<name>.json`;
  вибір — `--profile <name>`, або `--config FILE` для довільного конфіга.
- Тимчасові конфіги (зокрема пулу Gemini) мають префікс `.config-pool-` і видаляються після запуску.
- Live backend використовує розділ `llm`; окремого backend handoff немає.

## 7. Лор, canonical і QA
- `canonical` (детермінований, GPU-free) сканує `.rpy` поза `tl/` і пише `cache/canonical.json`:
  named/generic/narrator-коди, імена й стать.
- `lore` (map-reduce з LLM, рубрика `lore-v2`) генерує `lore.json`: кожен map-факт має
  дослівну цитату з реплік мовця, `manual: true` картки не перезаписуються, generic-коди
  не надсилаються в LLM.
- `lore-audit` перевіряє `lore.json` без LLM проти canonical і `glossary.json`;
  `--strict` повертає exit 1 лише за наявності помилок.
- `qa_scan` має категорію `unknown_word` (warning, з `warning_allowlist`) через
  опційний hunspell-словник `uk_UA` (`renpy_tl/spellcheck.py`, `spylls`; вимкнено без
  `spellcheck.enabled`/словника/`spylls`), той самий gate діє в `translate` (`draft_gate_errors`).
- `qa_scan` має категорію `speaker_name` (warning, з `warning_allowlist`; `qa/qa_speaker_names.py`,
  GPU-free): імена мовців із `Character(_("..."))` порівнюються з вживанням в українському
  тексті (відмінювання/дефіс/чергування кінцівок допускаються) та з `name_uk` в
  canonical/lore; розбіжність перекладеної назви (`strings:`) від канону — окрема знахідка.
- `qa` = `qa_scan` → `qa_technical` → `qa_judge` → `qa_repair`, один звіт
  `build/qa_report.json`, перетинні знахідки об'єднуються; `--apply` застосовує правки repair.
  OK, сам `qa_scan` друкує звіти в `build/` профілю за замовчуванням
  (`<build_dir>/qa_findings.jsonl`, `<build_dir>/qa_summary.json`), а не в поточну теку.
- QA-суддя на Qwen4 використовує `llm.judge_reasoning_effort` (типово `low`; у профілі `desert_stalker` — `high`); перекладач —
  `llm.extra_body.reasoning_effort` (`none`, ретрай `low`).
- QA-суддя будує той самий контекст, що й перекладач (system prompt, вибірковий
  lore/glossary, gender, interpolation-правила, `context`/`context_after`), плюс QA-override
  і рубрику; дефолт `rubric_version` — `v2`.
- Відповідь судді компактна: об'єкт `verdicts` (ключі "0".."N-1": номер
  рядка батчу -> вердикт) + `details` лише для non-ok
  (`index`/`categories`/`comment`/`suggested_uk`).
- Рубрика судді v3 (`JUDGE_PROMPT_VERSION = 3`): `ok` — зміст повний, граматика/рід/
  звертання/імена/терміни без помилок; `minor` — стилістика/лексика/відтінок, граматичні
  помилки, неправильний рід/звертання, спотворене ім'я/термін, посимвольна транслітерація
  вигуку; `major` — лише суттєве спотворення/втрата змісту, обрив, росіянізм, рід/«ви» до
  гравця, зламані теги/плейсхолдери, нечитабельність; сумнів → `minor`.
- Під час активного прогону судді глосарій/lore/промпт не змінюються (інвалідує `prompt_sha`);
  прогін можна обмежити `keys_file` (виключити файли на ручний аудит).
- Кеш вердиктів ключується `(key, uk_sha1, rubric_version, prompt_sha)`: `prompt_sha`
  хешує промпт судді/перекладача, глосарій, lore, `context_after`, правила роду/інтерполяцій
  і схему; зміна будь-чого з цього інвалідує вердикти, а `--backend`/`--model`/`--models`
  ні (кеш спільний між gemini і local; `--cached-models` лише звужує моделі; старі записи
  без `prompt_sha` — застарілі).
- Статичний префікс промпта судді (рубрика, QA-override, статичні інструкції
  перекладача, правило роду) стоїть перед динамічним lore/glossary — для
  кешування префікса сервером.
- Суддя зупиняє етап після `judge_consecutive_errors` (типово 3) мережевих
  помилок поспіль або одразу за добової квоти; мережева помилка не ділить батч.
- Однакові (`speaker`+`en`+`uk`) рядки оцінюються один раз (вердикт
  копіюється на повтори й перевикористовується з кешу за іншим ключем);
  `qa --selective` / `qa_judge.py --selective` судить лише знахідки сканерів
  + контрольну вибірку `--control-sample` (seed `--seed`).

## 8. Gemini pool wrapper
- `translate_gemini_pool.py` виконує послідовний пул моделей без зміни початкового конфігу.
- `gemini_pool.subprocess_timeout` обмежує тривалість дочірнього `pipeline.py translate` (типово 3600 с).
- При `subprocess.TimeoutExpired` зберігаються часткові `stdout`/`stderr`, повідомлення про тайм-аут
  і повідомлення про вичерпану денну квоту API (у логу, виводі й перевірці `DAILY_QUOTA`).
- API-ключ передається через `LLM_API_KEY`; тимчасовий JSON містить лише `llm.api_key_env`.
- Кожен запис `logs/gemini_pool.log` починається з локального timestamp.
