# Українізатор для Ren'Py (en -> uk) — універсальний пайплайн

Автоматизований, відтворюваний пайплайн для перекладу візуальних новел на рушії **Ren'Py**
з англійської на українську мову через локальну OpenAI-сумісну LLM. Проєкт не прив'язаний
до конкретної гри: усе, що залежить від тайтла, зберігається в конфігу/профілі, глосарії
та в теці робочої гри.

## ГОЛОВНЕ: прогін «з нуля» на новій справжній грі (з LLM)

Це головна робоча інструкція: від чистої інсталяції гри до перевіреного релізного ZIP.
Виконуйте кроки по порядку з кореня проєкту; усі команди для конкретної гри — з
`--profile <ім'я>`. Далі нижче в README — повна довідка по окремих командах.

### 0. Передумови

- Windows + PowerShell. Python 3.9+: або системний `python`, або вбудований
  `"<RENPY_SDK>\lib\py3-windows-x86_64\python.exe"`. У прикладах — `python -X utf8`
  (щоб український вивід не падав у cp1251-консолі).
- Ren'Py SDK тієї ж версії, що й у гри → шлях `sdk_dir` у конфізі (потрібен для `templates`,
  `lint`, `build`).
- `unrpyc` у `tools/unrpyc-master/unrpyc.py` (якщо немає:
  `git clone https://github.com/CensoredUsername/unrpyc tools/unrpyc-master`).
- Шрифти `assets/fonts/` (Montserrat + OFL.txt), шим `assets/tl/uk_terms.rpy` і словник перевірки слів `assets/hunspell/uk_UA/` уже в репозиторії.
- Опційно для `spellcheck`: `python -m pip install spylls` (див. «Перевірка слів за словником»).
- Чиста копія гри (окремо від робочої інсталяції) — для ручної перевірки патчу.
- **LLM-сервер для live-перекладу — Qwen4-35B-A3B-Cyber-MLfix (порт 10108):**
  ```powershell
  # 1) якщо GPU зайнятий іншою моделлю (типово Nemo 10107) — спершу зупинити її;
  # 2) запускати ЛИШЕ .bat-лончером у ВИДИМОМУ вікні (без -WindowStyle Hidden):
  Start-Process -FilePath 'C:\basalt090\start_basalt_qwen4.bat'
  # 3) перевірити, що модель слухає порт:
  Invoke-RestMethod http://127.0.0.1:10108/v1/models   # має повернути Qwen4-35B-A3B-Cyber-MLfix
  ```
  Правила: локальні моделі — лише через `C:\basalt090\start_basalt_<порт>.bat`, не вручну
  `basalt.exe`; на 16 ГБ GPU — лише одна модель; параметри (kv, ctx, alias, vram) не збирати
  руками. Після завершення робіт повернути резидентну Nemo:
  `Start-Process -FilePath 'C:\basalt090\start_basalt_10107.bat'`. Nemo (10107) для live-перекладу
  не використовується.

### 1. Створити профіль гри

```powershell
python -X utf8 pipeline.py init-profile mygame
```

Створює `profiles/mygame/` з `config.json`, `glossary.json`, `README.md`, `release_README.md`.
Повторний виклик наявні файли не перезаписує (`--force` — перезаписує). Профіль ізолює
`workspace/`, `cache/`, `build/`, `logs/`; тека `profiles/` у `.gitignore` і в git не потрапляє.

### 2. Налаштувати `profiles/mygame/config.json`

Обов'язково під конкретну гру:

- `game_dir` — корінь інсталяції (тека, у якій лежить `game/`), напр. `E:/games/MyGame`.
- `sdk_dir` — Ren'Py SDK цієї гри.
- `llm`:
  ```json
  {
    "base_url": "http://127.0.0.1:10108/v1",
    "model": "Qwen4-35B-A3B-Cyber-MLfix",
    "temperature": 0.0,
    "retry_temperature": 0.7,
    "retry_reasoning_effort": "low",
    "judge_reasoning_effort": "low",
    "json_schema": true,
    "extra_body": {"reasoning_effort": "none", "max_tokens": 4096},
    "timeout": 900
  }
  ```
  `retry_temperature` — температура повторних спроб після відхилення batch-gate (0 = вимкнено
  піднесення, фікс 0.3 не застосовується; якщо поле відсутнє — 0.7).
  `retry_reasoning_effort` — `reasoning_effort` для повторних спроб: порожньо (авто) —
  `"low"` лише якщо в `extra_body` є `reasoning_effort` (напр. Qwen4 з `"none"`); можна
  задати явно (`"high"`), `""`/`null` — не перевизначати. Якщо `reasoning_effort` немає
  ні в `extra_body`, ні в цьому полі, ретрай його не передає взагалі (сумісність із
  нерозумованими моделями, напр. архівною Gemma).
  `judge_reasoning_effort` — `reasoning_effort` для QA-судді (`qa_judge`): перекриває
  `extra_body.reasoning_effort` перекладача (`"none"`), типово `"low"`, у профілі
  `desert_stalker` — `"high"` (кеш від рівня не залежить — для іншого рівня беріть окремий
  `--cache`); порожнє/відсутнє — суддя успадковує `extra_body` як є (зворотна сумісність).
- `batch_size` (типово 40), `translate_workers` (типово 1 — партії по черзі; N>1 перекладає
  до N партій файлу паралельно, контекст партії бачить лише вже завершені попередні),
  `retries` (2 — початкова спроба + один повтор), `lore_min_lines`
  (20–30),
  `release_readme` (`release_README.md`), `archive_name` (`mygame_ukrainian_patch.zip`).
- `quality_loop` (опційний, за замовчуванням вимкнено):
  ```json
  {"enabled": false, "max_rounds": 2, "min_ok": 0.98,
   "judge_reasoning_effort": "high", "temperature": 0.7, "batch_lines": 30,
   "include_manual": false, "editor_max_tokens": 16384, "judge_max_tokens": 0,
   "include_cache_hits": false, "edit_retries": 1}
  ```
  Вбудований цикл якості у `translate` (суддя → редактор → переоцінка; див. розділ 6).
- За потребою: `gender` (`{"enabled": true, "pronoun_variable": "...", "masculine_values": [...],
  "feminine_values": [...]}` — якщо в грі є вибір статі/займенників гравця),
  `replaceable` (змінні `[..]`, які LLM може перебудовувати), `system_extra` (додаткові правила
  промпту/звертання), `ui_skip` (маски файлів без UI-сканування), `keep_fonts` (маски
  шрифтів-іконок), `uk_terms` (шлях до шима, напр. `../../assets/tl/uk_terms.rpy`; без поля
  шим не копіюється), `test_game_dir` (окрема чиста копія гри для автокопіювання збірки; **не**
  вказувати робочу інсталяцію).

Відносні шляхи в конфізі (`workspace`, `cache`, `glossary`, `fonts_dir`, …) резолвляться від теки
профілю, тож `workspace/` гри ніколи не змішується з іншими.

### 3. Заповнити `profiles/mygame/glossary.json` (робити ДО перекладу)

Найбільший вплив на якість має саме глосарій — його зміна змінює fingerprint кешу, тому
заповнюйте до масового `translate`. Схема — `glossary.example.json`:

- `characters` (код мовця → ім'я/роль/стать/звертання) та `speaker_gender` (m/f для кодів) —
  щоб рід дієслів у репліках був правильний;
- `terms` — власні назви, топоніми, фракції, терміни (українські відповідники);
- `address` / `style` — «ти/ви», стиль наративу, заборонені кальки/росіянізми, вигуки;
- `player` — як звати гравця/звертатись до нього.

### 4. Детерміновані етапи (без LLM)

```powershell
python -X utf8 pipeline.py extract   --profile mygame   # розпакувати .rpa/.rpyc у workspace
python -X utf8 pipeline.py templates --profile mygame   # згенерувати структуру tl/ukrainian
python -X utf8 pipeline.py ui        --profile mygame   # рядки інтерфейсу поза шаблонами
python -X utf8 pipeline.py scan      --profile mygame   # обсяг рядків і змінні [..]
python -X utf8 pipeline.py canonical --profile mygame   # таблиця персонажів → cache/canonical.json
```

`scan` покаже, скільки рядків під переклад та які `[persistent.*]`/змінні є (звідси — `replaceable`
і `gender`). `ui` кладе результати в `build/ui_review.tsv`; вичитку дивіться в розділі «Етап `ui`».

### 5. Лор (LLM, map-reduce) і аудит (без LLM)

```powershell
python -X utf8 pipeline.py lore       --profile mygame   # → lore.json (факти з цитатами), кеш у cache/lore_chunks.jsonl
python -X utf8 pipeline.py lore-audit --profile mygame --strict
```

- Кожен факт має дослівну цитату з реплік мовця; generic-коди в LLM не йдуть.
- `lore-audit --strict` має бути **0 errors** (infos — для ручної вичитки `build/lore_audit.tsv`).
- Картки з `manual: true` (ваші правки в `lore.json`) не перезаписуються генерацією.
- `lore_min_lines` не завадить прогону: короткі файли пройдуть без карток.

### 6. Переклад (LLM)

Спочатку короткий пробний прогін — оцінити якість і швидкість:

```powershell
python -X utf8 pipeline.py translate --profile mygame --only "script.rpy" --limit 40
```

Подивіться кілька рядків у `profiles/mygame/workspace/game/tl/ukrainian/script.rpy`. Якщо
якість ок — повний прогін у фоні з логом:

```powershell
New-Item -ItemType Directory -Force profiles/mygame/logs | Out-Null
$p = Start-Process python -ArgumentList @('-X','utf8','pipeline.py','translate','--profile','mygame') `
     -RedirectStandardOutput profiles/mygame/logs/translate.log `
     -RedirectStandardError  profiles/mygame/logs/translate.err -PassThru
Get-Content profiles/mygame/logs/translate.log -Tail 5 -Wait
```

Що варто знати під час прогону:

- `translate` ідемпотентний: його можна переривати (Ctrl+C) і запускати знову — прогрес у
  `cache/translations.jsonl`; повторний запуск не перекладає вже готові файли.
- Рядок `LLM Qwen4-35B-A3B-Cyber-MLfix: рядків N … с …` показує швидкість кожного запиту.
- Кінець прогону `exit 2` означає, що лишилися невалідні/порожні рядки — їх треба виправити
  (див. крок 9), а не «догнати» наосліп.
- Точково перекласти вибрані ключі: `translate --keys FILE`; застосувати translation memory
  без LLM: `translate --apply-tm` (за замовчуванням TM лише пропонує збіги в `build/tm_review.tsv`).
- `cache-status --profile mygame` показує стан кешу й причину інвалідації fingerprint; старі
  записи після зміни глосарію/промпту — це нормально, `tl/*.rpy` від цього не змінюється.
- Детермінований **batch gate** перевіряє кожного кандидата ще до запису в кеш: синтаксис і
  теги, граматику плейсхолдерів (перед `[persistent.x]` не стають відмінювані прикметники/
  займенники чи прийменники — правило додається в промпт автоматично, якщо в `glossary.json`
  є `interpolations`), заборонені відповідники з `forbidden_uk`, узгодження роду мовця
  (`speaker_gender`), формальне «ви» до гравця в оповіді (`player_address: "informal"` в
  `glossary.json` — narrator має звертатися на «ти»; порожнє/відсутнє поле = вимкнено),
  формальне «ви» від мовців зі списку `address_informal_speakers` у `glossary.json`
  (коли в джерелі однинне «you» без плюральних маркерів; порожній список = вимкнено),
  змішані кирилично-латинські токени, розбиті літери (`□□`, U+FFFD), англійські
  залишки (2-літерні токени поза джерелом і часті англійські слова зі списку
  `ENGLISH_COMMON_WORDS`; URL-и та теги `{a=…}…{/a}` вирізаються, терміни
  `do_not_translate` — виняток),
  довжину видимого тексту (`max_line_chars` у `config.json`, 0 = вимкнено; пер-файлові
  ліміти `max_line_chars_rules` — список `{file, contains, max}`, перше правило-матч
  перекриває глобальний), порожні/незмінені переклади, співвідношення довжин до оригіналу
  (`max_length_ratio`/`min_length_ratio`/`length_ratio_min_chars`) та терміни
  `glossary.do_not_translate` (термін з джерела мусить лишитися в перекладі). Перед gate
  текст гігієнізується (`hygiene_text`: подвійні пробіли, пробіли перед розділовими
  знаками і всередині дужок прибираються, вміст тегів/плейсхолдерів — ні).
  `config.context_after` (за замовчуванням 0) передає в payload до `context_after`
  наступних N рядків після батчу — це довідковий контекст, модель їх не перекладає.
  Рядок, що не
  пройшов, не потрапляє в результат/кеш, а причина йде в `note` наступної спроби; payload
  цієї спроби додатково містить `previous_uk` (відхилений текст), щоб модель не повторювала
  ту саму конструкцію, і виконується з температурою `llm.retry_temperature` (за замовчуванням
  0.7) для розмаїття формулювань; для reasoning-моделей повтор additionally піднімає
  `reasoning_effort` до `low` (або значення `llm.retry_reasoning_effort`) — див. `llm`
  вище; після усіх спроб рядок лишається у `failures` (exit 2).
- Невдалі рядки після вичерпання спроб позначаються порожнім перекладом (`X ""` у `tl/*.rpy`),
  тож `scan`/`validate` бачать їх як неперекладені; ручні правки з `manual.jsonl` не затираються.
- Після прогону `translate` пише артефакти `build/translation_failures.tsv`
  (`file`, `key`, `line`, `speaker`, `en`, `reason`) і `build/translation_failures_keys.txt`
  (ключі по одному на рядок; порожній, якщо невдалих рядків немає). Передати їх «іншій моделі»
  можна так: `python -X utf8 pipeline.py translate --keys <build>/translation_failures_keys.txt
  --config <інший-конфіг>` — перекладуться лише ці ключі, кеш і решта файлів не чіпаються.

**Quality-loop (суддя → редактор → переоцінка), `quality_loop.enabled: true`.** Після
завершення рядків файлу (перед записом у `tl/*.rpy`) `translate` у тому самому прогоні:
(1) оцінює щойно перекладені рядки QA-суддею з тим самим промптом/рубрикою/схемою, що й
`qa_judge` (вердикти пишуться в `cache/qa_judgements.jsonl` поруч із кешем перекладу —
той самий формат запису з `prompt_sha`, тож подальший `qa` не перепитує їх); (2)
редактор переписує не-ok рядки з коментарями судді (пакети по `batch_lines`,
`temperature`/`judge_reasoning_effort` із `quality_loop`); (3) кандидат приймається
лише якщо проходить `draft_gate_errors` (інакше лишається попередній текст). Цикл
триває до `max_rounds` раундів або доки частка `ok` не досягне `min_ok`; прийняті
варіанти одразу оновлюють `values`, кеш перекладу й записуються звичайним `write_values`.
Помилка транспорту/квоти не валить переклад: лог («суддю/редактора зупинено») і зупинка
циклу для цього файлу, наведені вердикти лишаються. Після циклу — рядок статистики
`quality: ok <N>/<M> (<pct>%) після <r> раунд(ів) (на вході <p0>%)`.
`quality_loop.include_manual: true` додає до циклу manual-рядки файлу (з `manual.jsonl`),
а прийнятий редакторський варіант записується в `manual.jsonl` новим рядком (перекриває
старий, як `import-review`). `quality_loop.include_cache_hits: true` додає до циклу й
решту рядків файлу (не свіжі й не manual) — прийнятий варіант для них пишеться в кеш
перекладів, не в `manual.jsonl`.
`quality_loop.editor_max_tokens` (типово 16384) і `quality_loop.judge_max_tokens`
(типово 0 = брати `llm.extra_body.max_tokens` як раніше) переважають `max_tokens` лише
в запитах редактора/судді — cfg і fingerprint не змінюються. Невалідна JSON-відповідь
редактора на пакеті не валить цикл: пакет ділиться навпіл (рекурсивно до 1 рядка),
одиночний рядок після `edit_retries` (типово 1) додаткових спроб із `temperature + 0.1`
пропускається (`quality: редактор пропустив N рядків`), зібрані редагування лишаються.
За замовчуванням (`enabled: false`) поведінка `translate` не змінюється: ані запитів,
ані рядка статистики.

### 7. Валідація і QA

```powershell
python -X utf8 pipeline.py validate --profile mygame
python -X utf8 pipeline.py qa --dry-run --backend local --profile mygame   # без HTTP, лише перевірка етапів
python -X utf8 pipeline.py qa --backend local --profile mygame             # суддя: Gemini → fallback Qwen4
```

- `validate`: помилки (зламаний синтаксис/теги/`{ukg=...}`/втрачені змінні) **зупиняють** `build`;
  евристики роду/стилю — лише попередження. Вивантажити помилки:
  `python -X utf8 pipeline.py validate --profile mygame --report profiles/mygame/build/errors.tsv`.
- `qa` = `qa_scan` → `qa_technical` → `qa_judge` → `qa_repair` з одним звітом
  `build/qa_report.json`. Суддя: спершу хмарний Gemini (`--backend gemini`, ключ `google` з
  OpenCode credentials → `LLM_API_KEY`, у файли/git не записувати; квота лише на flash-моделях);
  якщо квота вичерпана (HTTP 429) або немає ключа — локальний Qwen4 (`--backend local`,
  reasoning `low`). Gemma/Nemo для судді не використовуються.
- Вичитка знахідок: `build/qa_review.tsv` (priority/triage/…/en/uk/detail), ручні правки —
  лише через `manual.jsonl`/`apply` (крок 9).

### 8. Маніфест джерел і збірка ZIP

```powershell
python -X utf8 pipeline.py manifest --update --profile mygame   # базовий маніфест SHA-256 джерел
python -X utf8 pipeline.py build --profile mygame               # validate + lint + ZIP
```

- Якщо є неперекладені рядки, `build` без `--allow-partial` зупиняється; з `--allow-partial`
  попереджає, пише `build/untranslated.tsv` і кладе в ZIP англійські оригінали цих рядків.
- Результат: `profiles/mygame/build/<archive_name>` — ZIP із текою `game/` (усередині
  `tl/ukrainian/`: `*.rpy`, `fonts.rpy`, `init_lang.rpy`, `uk_terms.rpy` (за `uk_terms`),
  `fonts/` + `OFL.txt`) та
  опційним `README.md` із `release_readme`.

### 9. Ручні правки (єдине джерело правди — `manual.jsonl`)

`workspace/game/tl/ukrainian/*.rpy` напряму не редагуємо. Цикл виправлення:

```powershell
# 1) підготувати TSV: колонки key, uk (, file); напр. з build/errors.tsv або власного списку
python -X utf8 pipeline.py apply profiles/mygame/build/fixes.tsv --profile mygame
python -X utf8 pipeline.py validate --profile mygame
python -X utf8 pipeline.py build --profile mygame        # перезібрати ZIP
```

`apply` застосовує всі записи `cache/manual.jsonl` (останній перевага) і сам оновлює відповідні
`.rpy`; він же сам приймає TSV (імпорт + застосування). `import-review` лише дописує записи в
`cache/manual.jsonl` і НЕ змінює `.rpy`, тому після нього потрібен наступний `apply`. Після виправлень
у глосарії/лорі достатньо `translate --keys <файл з ключами>` або `translate --only <маска>`.

### 10. Оновлення гри (патч на нову версію)

```powershell
python -X utf8 pipeline.py extract --force --profile mygame    # перевитягти оновлені джерела
python -X utf8 pipeline.py templates --profile mygame           # додати нові tl-файли
python -X utf8 pipeline.py ui --profile mygame                  # нові UI-рядки в ui_strings.rpy
python -X utf8 pipeline.py manifest --profile mygame            # → build/source_changes.tsv (звіт до оновлення базового маніфесту)
python -X utf8 pipeline.py translate --changed --profile mygame # змінені/нові файли + ui_strings.rpy
python -X utf8 pipeline.py validate --profile mygame
python -X utf8 pipeline.py build --profile mygame
python -X utf8 pipeline.py manifest --update --profile mygame   # зберегти новий базовий маніфест
```

### 11. Перевірка на справжній грі (вручну, обов'язково)

1. Взяти **чисту копію** гри (ніколи не робочу інсталяцію).
2. Розпакувати ZIP і скопіювати `game/` у корінь копії гри (зливаючи з наявною `game/`;
   оригінальні `.rpy`/`.rpa` не змінюються — додається `game/tl/ukrainian/`).
3. Запустити гру через SDK/штатний exe й перевірити: українська ввімкнулась автоматично
   (`init_lang.rpy`), кирилиця рендериться (шрифти), головне меню/екрани/підказки читаються,
   теги `{i}/{b}` і `[...]` не зламані, save/load працює, `lint` без помилок.
4. Прогнати чекліст нижче.

### Чекліст приймання нової гри

- [ ] `extract` не змінив оригінальну інсталяцію (усі зміни лише в `profiles/mygame/workspace`).
- [ ] `scan` → `validate` (exit 0, помилок 0; неперекладених 0 або свідомо прийнято з `--allow-partial`).
- [ ] `lint` (у `build`) без помилок.
- [ ] `lore-audit --strict` → 0 errors; `glossary.json` містить усіх персонажів/терміни.
- [ ] Гра з патчем запускається: мова, шрифти, меню, діалоги, збереження.
- [ ] ZIP містить `game/tl/ukrainian/*.rpy`, `fonts.rpy`, `init_lang.rpy`, `uk_terms.rpy` (за `uk_terms`),
      `fonts/` + `OFL.txt`, опційний `README.md`.
- [ ] Повторний `translate` ідемпотентний (0 нових запитів на незмінені файли).
- [ ] `manifest --update` → `translate --changed` коректно підхоплює оновлення гри.
- [ ] `python -m unittest discover -s tests` зелений після будь-яких правок коду пайплайна.

### Типові проблеми

| Симптом | Причина / рішення |
|---|---|
| `BACKEND DOWN` / `connection refused` | не запущено лончер моделі, інша модель займає GPU, або не той порт (`/v1/models` має віддати `Qwen4-35B-A3B-Cyber-MLfix` на 10108) |
| `translate` завершився з `exit 2` | лишилися невалідні/порожні рядки: `validate --report` → виправити через `manual`/`apply` або `translate --keys` |
| `validate` скаржиться на `config.language already defined` | гра сама робить `define config.language` — оновіть код (актуальний `init_lang.rpy` генерується як `init 1 python`) |
| `cache-status` показує «застарілих N» | нормально після зміни глосарію/lore/промпту; старі `tl/*.rpy` не перезаписуються, новий прогін оновлює метадані |
| `lint` / `build` не бачить SDK | `sdk_dir` у конфізі вказує на іншу версію Ren'Py або неіснуючий шлях |
| `templates` нічого не додав | забули `extract` або `game_dir` вказує не на теку з `game/` |
| Модель зупинилась / OOM на GPU | на 16 ГБ має бути лише одна модель: зупиніть попередню перед запуском нової лончером |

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

## Коротка довідка: швидкий старт для нової гри (7 кроків)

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
   Шим `uk_terms.rpy` (відмінювання динамічних значень) лежить у `assets/tl/uk_terms.rpy`.
   Щоб увімкнути його, вкажіть шлях у полі `uk_terms` профілю; лише тоді файл копіюється
   в `tl/ukrainian/uk_terms.rpy` під час `build`/`validate`. Без поля копії немає.
6. **LLM backend.** За замовчуванням — Qwen4 (`Qwen4-35B-A3B-Cyber-MLfix`,
   `http://127.0.0.1:10108/v1`, `temperature` 0.0, `reasoning_effort: none`,
   `max_tokens: 4096`). Nemo (10107) для живого перекладу не використовується без явного
   рішення користувача.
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
та виправленнями. Окремий `qa_scan` теж за замовчуванням пише `qa_findings.jsonl` і
`qa_summary.json` у `build/` профілю (не в поточну теку); `--out`/`--summary`
перевизначають шляхи. Перевірки `qa_scan`/`qa_technical`, що описують одну й ту саму проблему
(теги/гілки, довжина, росіянізми), об'єднуються в одну знахідку з переліком джерел
(`sources`/`categories`); `--backend`, `--models`, `--cached-models`, `--verdicts`,
`--dry-run`, `--generate` передаються відповідним QA-модулям. `qa_scan` також перевіряє
імена мовців (категорія `speaker_name`, warning, `warning_allowlist`): ім'я з
`Character(_("..."))` має збігатися з вживанням в українському тексті (відмінювані
форми допускаються) і з `name_uk` в canonical/lore; логіка — у `qa/qa_speaker_names.py`
(детермінована, GPU-free).

Суддя (`qa_judge` / етап `judge` у `qa`) спершу йде на хмарний **Gemini**
(`--backend gemini`, OpenAI-сумісний endpoint `generativelanguage.googleapis.com/v1beta/openai`,
ключ `google` із OpenCode credentials → `LLM_API_KEY`; квотовані лише flash-моделі на кшталт
`gemini-3.5-flash`). Якщо квота вичерпана (HTTP 429/quota) або ключа немає — запасний варіант:
локальний **Qwen4** (`Qwen4-35B-A3B-Cyber-MLfix`, `127.0.0.1:10108`, з розділу `llm`
профілю; `reasoning_effort` судді бере з `llm.judge_reasoning_effort`, типово `low`/ у
`desert_stalker` — `high`, а не з `extra_body.reasoning_effort` перекладача). Gemma/Nemo та
інші моделі для судді не використовуються.

Суддя будує контекст так само, як перекладач: той самий системний промпт
(`renpy_tl.llm.system_prompt`), вибірковий lore/glossary-контекст, правило роду мовців,
правила інтерполяцій та `context`/`context_after` (у payload — ще й `gender` рядка);
поверх — QA-override (оцінка, не переклад) і рубрика судді. Через це дефолт
`--rubric-version` піднято до `v2` (старі `v1`-оцінки не перевикористовуються без
контексту); `--rubric-version` у CLI лишився.

Кеш вердиктів (`cache/qa_judgements.jsonl`) ключується
`(key, uk_sha1, rubric_version, prompt_sha)`, де `prompt_sha` — SHA-256 промпта судді,
системного промпта перекладача, глосарію, `lore.json`, `context_after`, правил
роду/інтерполяцій і схеми відповіді. Зміна глосарію, lore чи промпта інвалідує старі
вердикти, а зміна `--backend` (gemini ↔ local) або моделі — ні: вердикти різних моделей
перевикористовуються (`--cached-models` лише звужує коло моделей). Старі записи без
`prompt_sha` вважаються застарілими й переоцінюються.

Відповідь судді — компактна: об'єкт `verdicts` (рівно по одній властивості на
кожен рядок батчу: ключі "0".."N-1" — номер рядка -> вердикт) і `details` лише
для рядків з оцінкою, відмінною від `ok`
(`index`/`categories`/`comment`/`suggested_uk`). Об'єктна граматика
гарантує наявність усіх вердиктів (масив на великих батчах давав ~50%
невалідних відповідей через пропущені елементи) і зменшує completion-токени;
запис кешу та `rubric_version: v2` не змінилися.

Промпт судді починається зі статичного префікса (рубрика, QA-override, статичні
інструкції перекладача, правило роду мовців), а вибірковий lore/glossary та
правила інтерполяцій ідуть після нього — сервер із кешуванням префікса
перевикористовує його між батчами.

Рубрика судді (v3, `JUDGE_PROMPT_VERSION = 3`): `ok` ставиться лише коли зміст повний,
українська граматично правильна й природна, а рід/звертання/відмінки/імена/терміни без
помилок; до `minor` належать стилістика/лексика/відтінок, граматичні помилки, неправильний
рід чи звертання, спотворене ім'я/термін глосарію, посимвольна транслітерація вигуку;
`major` — лише суттєве спотворення/втрата змісту, обрив, росіянізм, рід/«ви» до гравця,
зламані теги/плейсхолдери чи нечитабельність; сумнів → `minor`. Лояльніші старі правила
`minor` не повертати: калібрування показало низьку точність `major` (~18%) і шумні `minor`
(≈78% — стилістичні причіпки).

Практика ручних правок за вердиктами судді: кожен `major` перевіряти вручну (суддя
ставить його агресивно), не застосовувати `suggested_uk` наосліп; у TSV для `uk`
багаторядкових рядків використовувати літеральний `\n` (як у джерелі Ren'Py), бо
`import-review` відхиляє справжні переноси, а валідатор рахує токени `\n`. Під час
активного прогону судді не змінюйте `glossary.json`/`lore.json`/промпт — це змінює
`prompt_sha` й інвалідує кеш; щоб виключити файли з QA (наприклад, для ручного аудиту),
передайте `keys_file` з ключами без цих файлів у `qa_judge.run` (конфіг не змінюється).

Стандарт звуків дій у зірочках: `*slurp*` → `*хлюп*` (`*хлюпання*` допустимо),
`*gulp*` → `*ковток*` (або `*глитає*`), `*cough*` → `*кашель*` (`*приглушене кашляння*`),
`*sniff*` → `*принюхується*`, `*sucking*` → `*смокче*`. Заборонені кальки: сьорб, сльорп,
глут, чмок, чмокає, чавкає, сплеск, кашляє, хлюпає, ковтає.

Прогін зупиняється (abort), якщо вичерпано добову квоту (одразу) або поспіль
сталося `judge_consecutive_errors` (типово 3) мережевих/HTTP-помилок; через
мережеву помилку батч не ділиться навпіл (ділиться лише за помилок валідації).

Однакові рядки (`speaker` + `en` + `uk`) оцінюються один раз: вердикт
розповсюджується на всі повтори (навіть з іншим контекстом) і перевикористовується
з кешу, якщо вже є під іншим ключем. `--selective` (для `qa` або
`qa_judge.py`) судить лише рядки зі знахідками сканерів/техперевірок плюс
випадкову контрольну вибірку `--control-sample N` (типово 20, seed `--seed`);
решта рядків лишається без оцінки судді.

Перевірка глосарію (`QA-05`) бере з `glossary.terms` лише сам термін без нотатки в дужках
(`Зета (місто-держава)` → `Зета`) і приймає обмежений набір українських відмінкових закінчень
(`Старому Каїрі`, `Згнилими`). Похідні слова (`рейдерське`, `мутантський`) і чергування
голосних (`дім` → `домі`) лишаються попередженнями-кандидатами на вичитку.

## Перевірка слів за словником (`spellcheck`)

Детермінований (без LLM) gate слів, яких немає в українській мові («похуре»,
«потворщину», «Принайменш»). Використовує hunspell-словник `uk_UA` із
`assets/hunspell/uk_UA/` (`uk_UA.aff` + `uk_UA.dic`, MPL-1.1, на базі dict_uk) через
опційний пакет `spylls` (чистий Python):

```powershell
python -m pip install spylls
```

Конфіг профілю:
```json
"spellcheck": {
    "enabled": true,
    "dict_dir": "assets/hunspell/uk_UA",
    "allow_words": [],
    "allow_stems": []
}
```
`dict_dir` — відносний до теки профілю або абсолютний шлях (`init-profile` пише
абсолютний). `allow_words` — точні слова-винятки (сленг, вигуки, імена без lore),
`allow_stems` — основи (префікс слова, напр. `трах` → `трахати`, `трахаєшся`).

Де працює:
- `translate` — у `draft_gate_errors`: кандидат із невідомим словом відхиляється до
  запису в кеш/`tl`, причина йде в `note`, далі ретрай із `previous_uk`. Кеш-хіти теж
  проходять gate.
- `qa_scan` — категорія `unknown_word` (severity `warning`) по всьому `tl`; ключі з
  `warning_allowlist` ігноруються.

Що не перевіряється: теги `{...}`, плейсхолдери `[...]`, латиниця, URL, звуки в `*...*`,
однолітерні токени. Слова з `glossary.json`, `lore.json` і `cache/canonical.json`
(власні назви й терміни, з простим відмінюванням за основою) та `allow_words`/`allow_stems`
вважаються правильними; слово з великої літери всередині речення трактується як власна
назва й пропускається. Без `enabled: true`, без словника або без `spylls` перевірка
тихо вимкнена — пайплайн працює як раніше.

## Калібрування LLM-судді (`qa-calibrate`)
LLM-суддя не ідеальний, тому його оцінки періодично звіряють з людськими.
Команда GPU-free і LLM не викликає:
1. Зробіть вибірку перекладених рядків (детермінована, типове зерно 20261231):
   `& $py pipeline.py qa-calibrate --profile mygame --make-sample 300` —
   з'явиться `build/qa_gold_sample.tsv` (або `--out FILE`). За потреби суддя
   підтягується автоматично: `--judgements cache/qa_judgements.jsonl` бере
   останній запис для кожного ключа, а записи з невідповідним `uk`/`uk_sha1`
   або застарілим `prompt_sha` (інший промпт судді/глосарій/lore — та сама
   ідентичність кешу, що в `qa_judge`; `--allow-stale` повертає старі записи)
   ігноруються. Наявний файл без `--force` не перезаписується (щоб не втратити
   ручні оцінки).
   **Стратифікована вибірка:** рівномірна випадкова вибірка може майже не містити
   `major` (на профілі їх ~3–4 %), а прецизійність/повнота `major` — головна метрика
   судді. `--strata major=100,minor=100,ok=100[,unjudged=50]` (замість
   `--make-sample`) добирає фіксовані квоти по вердикту судді з
   `--judgements`; рядки без актуального вердикту потрапляють у `unjudged`.
   У TSV додаються колонки `stratum` (вердикт судді) і `weight = частка страти
   в популяції / вибірка`: за `--gold` ці ваги дають **зважені** (незміщені щодо
   популяції) плутанину/F1/agreement поруч із сирими, а також постратний блок
   (частка `human=major` у страті судді `major` — це precision судді по `major`,
   у стратах не-`major` — частота пропусків FN). Без '--strata' вибірка
   рівномірна, колонки `stratum`/`weight` порожні, метрики як раніше.
2. Вручну заповніть колонки `human_verdict` (`ok`/`minor`/`major`),
   `human_categories`, `human_note`.
3. Оцініть калібрування:
   `& $py pipeline.py qa-calibrate --profile mygame --gold build/qa_gold_sample.tsv --out-json build/qa_calibration.json`
   Звіт: матриця плутанини 3×3, per-class precision/recall/F1 (macro F1),
   бінарні метрики `major` (precision/recall/F1, FP/FN), agreement %; для
   стратифікованого TSV ще зважені метрики (`weighted`) і розбив по стратах
   (`strata`); старі TSV без колонки `weight` дають ті самі числа, що й раніше.
   Exit 1 лише якщо файл відсутній, немає колонок `human_verdict`/`judge_verdict`
   або 0 розмічених рядків; низька точність — не помилка.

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

## Спільний банк перекладів (bank)
`translation_bank` у конфігу — це JSON-файл (JSONL) мінімальних записів
`{"en", "uk", "gender"}`, спільний для всіх ігор: неймовід'язний від конкретної гри,
без лору/імен. Команда `pipeline.py bank --profile mygame` друкує статистику банку
(кількість записів, розподіл за родом); `bank --update` (або поле `translation_bank`)
зливає переклади профілю в банк: джерело А — `manual.jsonl` (перемагає), джерело B —
усі заповнені рядки `tl/<lang>/*.rpy`. Пари з власними назвами (евристика без
глосарію: велика літера всередині речення) пропускаються; запис атомарний, відсортований
за `(en, uk)`, UTF-8 без BOM, LF; повторний `--update` ідемпотентний (незмінені рядки
залишаються «своїми»). `--out FILE` пише в інший шлях, ніж конфіг.

Використання бану `translate` (лише без `--force`):
- **Точний збіг** en→uk: для порожнього рядка банк пропонує готовий переклад. Якщо рід
  мовця рядка не збігається з родом запису банку (або `--apply-tm` не задано) — збіг
  лише пропонується в `build/tm_review.tsv` (`matched_file=bank`), перекладає LLM;
  `--apply-tm` застосовує збіг одразу (запис у `tl/*.rpy`/кеш без LLM).
- **Few-shot стиль**: токенний пошук подібних записів (`bank_few_shot`, типово 3;
  0 — вимкнено) додає в кінець системного повідомлення блок прикладів
  (`bank_few_shot_min_score` типово 2 — поріг спільних токенів;
  `bank_few_shot_max_chars` типово 600 — ліміт довжини блоку).
- Хеш-сума банку (за наявності) входить у fingerprint кешу перекладу: зміна банку
  інвалідує старі записи так само, як зміна глосарія.

### Засівання з офіційних UI-перекладів Ren'Py

`tools/renpy_ui_bank.py` засіває банк офіційними рядками інтерфейсу/туторіалу рушія
Ren'Py (репозиторій `renpy/renpy`, ліцензія MIT; `launcher/game/tl/ukrainian/*.rpy|*.rpym`
і `tutorial/game/tl/ukrainian/*.rpy`):

```powershell
python tools/renpy_ui_bank.py --download --profile desert_stalker --report build/renpy_ui_bank_report.tsv
# або з локальною копією джерела: --src DIR (DIR/launcher/game/tl/ukrainian, DIR/tutorial/game/tl/ukrainian)
```

- `--download` тягне файли через GitHub API + raw (`--rev`, типово `master`) і кешує їх у
  `cache/renpy_ui_uk/<rev>/` (база кешу — `--cache`, типово тека `cache/` профілю);
  `--src` має пріоритет. `--profile` бере ціль із `translation_bank` конфігу (як
  `bank --update`), `--out FILE` перевизначає; `--dry-run` лише друкує лічильники.
- Фільтри: порожні пари; власні назви в `en`/`uk` (`bank.has_proper_name`); `uk` без
  кирилиці (ключові слова рушія типу `bar`/`selected`); `bank_key(en) == bank_key(uk)`;
  дедуплікація за `bank_key(en)` — перемагає ПЕРШЕ входження (порядок: файли
  `launcher/...`, потім `tutorial/...`, за іменем; усередині файлу — порядок появи),
  інші варіанти — конфлікти.
- Наявні записи банку НЕ перезаписуються (профільні пари мають пріоритет); запис
  атомарний, UTF-8 без BOM, LF, відсортований за `(en, uk)` — повторний запуск
  ідемпотентний (`додано 0`, файл байт-у-байт той самий). `--report FILE` пише TSV
  (`reason`, `file`, `en`, `uk`) з усіма відкинутими рядками та обидва варіанти
  конфліктів (спочатку прийнятий).
- Окрім банку, скрипт пише `renpy_ui_bank_keys.txt` поруч із цільовим банком —
  відсортований перелік `bank_key(en)` прийнятих офіційних пар (~1409 ключів;
  `--keys-out FILE` перевизначає шлях, `--dry-run` лише друкує лічильник).
  `bank --update`/`bank --prune` вживають цей файл як виняток: офіційні UI-рядки
  ніколи не фільтруються за довжиною.
### Фільтр банку (кількість слів / opener)

Довгі профільні рядки («суцільні» абзаци на 15–30 слів) погані як few-shot-приклади й
роздмажують банк. Секція `translation_bank_filter` в конфігу (типово вимкнена)
включає детермінований фільтр:

```json
"translation_bank_filter": {
    "enabled": true,
    "max_words": 8,
    "opener_max_words": 14,
    "openers": []
}
```

- `en_word_count` рахує латинські токени `[A-Za-z]+` у `en` (внутрішність
  плейсхолдерів типу `[persistent.da]` теж дає власні токени).
- `bank --update` пропускає пари, які не проходять фільтр (лічильник `фільтр N` у
  підсумку); `bank --prune` видаляє вже наявні довгі рядки:
  `python pipeline.py bank --prune --profile mygame --report build/bank_pruned.tsv`
  (TSV `en, uk, gender, words, reason`).
- Правилка: рядок лишається, якщо `bank_key(en)` є в `renpy_ui_bank_keys.txt`
  (офіційні UI-ключі), або довжина ≤ `max_words`, або рядок починається з opener-слова
  (`now/oh/hmm/okay/hey/please/…`, перший токен цілком, далі кінець/пробіл/`. , ! ? … ' -`)
  і довжина ≤ `opener_max_words`. `openers` — список/рядок слів (пустий список
  вимикає opener-правило; відсутнє поле — дефолтний набір).
- Запис атомарний, UTF-8 без BOM, LF, відсортований за `(en, uk)`; повторний
  `--prune` ідемпотентний (`видалено 0`). `--prune` без увімкненого фільтра — помилка.

### Вичитка банку моделлю (`tools/bank_review_apply.py`)

Експорт вичитки банку — JSONL вердиктів `{"id", "en", "uk", "gender", "type"}`
(тип: `помилка`/`пропозиція`; інші значення пропускаються). Інструмент детерміновано
застосовує вердикти до перекладу профілю:

```powershell
& $py tools/bank_review_apply.py --review logs/review_batch_001.jsonl --profile mygame --apply --update-bank
```

- Для кожного вердикта знаходяться **всі** рядки `tl`, у яких `bank_key(en)`
  збігається; немає жодного — `rejected (no_tl_line)`; якщо `uk` уже дорівнює
  поточному в усіх знайдених рядках — `skipped (unchanged)` (повторний прогін
  після застосування ідемпотентний).
- Запропонований `uk` перевіряється `validator.line_hard_errors` для **кожного**
  знайденого рядка: одна помилка відхиляє вердикт цілком (напр. закривний тег
  `{/i}`, якого немає в джерелі); причина — `hard_errors: …`.
- `--tsv` (типово `logs/review_fix_<stem>.tsv`) — TSV для `import-review` з
  колонками `file/key/en/uk` (один рядок на кожен знайдений дублікат; файл
  відносно `workspace/game/tl/<lang>`); `--report` (типово
  `<build_dir>/bank_review_apply_report.tsv`) — звіт `id/en/type/status/reason/rows`.
- `--apply` виконує `import-review`+`apply` на записаний TSV (пакетні функції,
  без підпроцеса); `--update-bank` — `bank --update` (банк підхоплює нові `uk`);
  `--dry-run` — лише підсумок у stdout, жодних файлів. Порожній TSV (0 accepted)
  — `import-review`/`apply` не викликаються («нічого застосовувати»).

## Оновлення гри й маніфест джерел
Базовий маніфест SHA-256 створюється командою `pipeline.py manifest --update` (зберігається як
`cache/source_manifest.json`). Після оновлення гри виконайте цикл:
`extract --force` → `templates` → `ui` → `manifest` (звіт) → `translate --changed` →
`validate` → `build` → `manifest --update`.
Прапорець `--changed` обмежує переклад доданими й зміненими `.rpy`/`.rpym`-джерелами,
а також перекладає `ui_strings.rpy`, якщо в ньому є нові/неперекладені рядки;
`manifest` без прапорців пише детальний звіт `build/source_changes.tsv` зі статусами added/changed/removed.

## Звіт помилок `validate --report`
```powershell
& $py pipeline.py validate --report errors.tsv   # --profile mygame за потреби
# відредагуйте колонку uk у errors.tsv, потім:
& $py pipeline.py apply errors.tsv
```
`validate --report FILE` записує TSV з колонками `file`, `key`, `en`, `uk`, `reason`:
один рядок на кожен рядок `tl/<lang>` з помилкою перевірки (теги, змінні,
лапки, синтаксис тощо; попередження роду у звіт не потрапляють). Виправте `uk` і застосуйте
`apply errors.tsv` — він додає записи в `manual.jsonl` і переписує `.rpy`; `import-review` лише
записує в `manual.jsonl` без зміни `.rpy`, тож самого його замало. Зайві колонки ігноруються.
Lint-помилки звіту не потрапляють (вони без ключів).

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
`import-review` НЕ змінює `.rpy` (лише дописує `manual.jsonl`), тому після нього обов'язковий
наступний `apply`; для ремонту `validate --report` достатньо `apply errors.tsv`.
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
Для живих перекладів — **Qwen4-35B-A3B-Cyber-MLfix** (порт `10108`,
launcher `C:\basalt090\start_basalt_qwen4.bat`). Параметри `llm` уже прописані в
`config.example.json`. Gemma 4 26B (`gemma4-un`, 10109) — архівна/опційна;
**Nemo** (порт `10107`) для живого перекладу не використовується; інший backend — лише
після явного рішення користувача. У цьому пайплайні Nemo не повертати — резидентною
лишається Qwen4 (10108).

Кожен запит до LLM друкує компактний рядок вимірювання
(`LLM Qwen4-35B-A3B-Cyber-MLfix: рядків 40 12.3 с prompt 3500 completion 900 73.2 ток/с спроб 1`) — токени беруться
з `usage` відповіді сервера, якщо він його повертає. Відповідь моделі — об'єкт
`{"translations": {"0": "…", "1": "…"}}` з ключами — точні `id` рядків `lines` (анти-зсув);
парсер ще приймає масив рядків і стару форму `{"id", "uk"}`, але пропущений чи зайвий ключ —
помилка, і батч іде в повтор. Контракт запиту змінено, тому `CACHE_FORMAT = 3`: старі fingerprint стають застарілими,
але вже перекладені `tl/*.rpy` лишаються як є.

## Пул Gemini
`translate_gemini_pool.py` послідовно запускає `pipeline.py translate` для моделей із
`gemini_pool.models`. `gemini_pool.subprocess_timeout` — ліміт на дочірній запуск (типово 3600 с);
після таймауту пул переходить до наступної моделі. API-ключ передається через `LLM_API_KEY`,
у тимчасовий JSON — `llm.api_key_env`. Лог `logs/gemini_pool.log` з локальним timestamp.
