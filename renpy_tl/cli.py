"""Ren'Py en->uk localization pipeline. Stdlib only, Python 3.9+."""
import argparse
import json
import sys
from pathlib import Path

from .bank import cmd_bank
from .build import cmd_build
from .canonical import cmd_canonical
from .common import ROOT, die, load_config, write_atomic
from .extract import cmd_extract, cmd_templates, cmd_ui
from .llm import (cmd_apply, cmd_cache_status, cmd_import_review, cmd_review,
                  cmd_scan, cmd_translate)
from .manifest import cmd_manifest
from .lore import cmd_lore
from .lore_audit import cmd_lore_audit
from .qa import cmd_qa
from .validator import cmd_validate

MODULE_ROOT = Path(__file__).resolve().parent.parent

def _profile_root():
    """Use the current project for CLI runs, while allowing ROOT to be patched in tests."""
    module_root = MODULE_ROOT
    root = Path(ROOT)
    if root.resolve() != module_root.resolve():
        return root
    return Path.cwd()


def find_profile_config(name):
    roots = []
    for root in (_profile_root(), Path(ROOT), MODULE_ROOT):
        root = Path(root)
        if root not in roots:
            roots.append(root)
    for root in roots:
        for candidate in (root / "profiles" / name / "config.json",
                          root / "profiles" / ("%s.json" % name)):
            if candidate.is_file():
                return candidate
    die("немає профілю %s (profiles/%s/config.json або profiles/%s.json)"
        % (name, name, name))


def cmd_init_profile(name, root=None, force=False):
    if not name:
        die("init-profile потребує <name>")
    root = Path(root) if root is not None else _profile_root()
    profile = root / "profiles" / name
    profile.mkdir(parents=True, exist_ok=True)
    skipped = []
    created = []

    def emit(filename, content):
        target = profile / filename
        if target.exists() and not force:
            skipped.append(filename)
            return
        write_atomic(target, content)
        created.append(filename)
    example = MODULE_ROOT / "config.example.json"
    if example.is_file():
        template = json.loads(example.read_text(encoding="utf-8-sig"))
    else:
        template = {}
    def shared(path):
        # Absolute project paths cannot be misresolved inside profiles/<name>/.
        return (MODULE_ROOT / path).resolve().as_posix()

    template.update({
        "game_dir": "PATH/TO/STEAM/GAME_ROOT",
        "sdk_dir": shared("renpy-sdk"),
        "unrpyc": shared("tools/unrpyc-master/unrpyc.py"),
        "fonts_dir": shared("assets/fonts"),
        "release_readme": "release_README.md",
        "replaceable": [],
        "gender": {"enabled": False},
        "glossary": "glossary.json",
        "lore": "lore.json",
        "tl_language": "ukrainian",
        "archive_name": "%s_ukrainian_patch.zip" % name,
        "extra_rpy": [],
    })
    template.setdefault("fonts", {"enabled": True})
    spellcheck = template.get("spellcheck")
    if not isinstance(spellcheck, dict):
        spellcheck = {}
    spellcheck.setdefault("enabled", True)
    spellcheck["dict_dir"] = shared("assets/hunspell/uk_UA")
    spellcheck.setdefault("allow_words", [])
    spellcheck.setdefault("allow_stems", [])
    template["spellcheck"] = spellcheck
    emit("config.json", json.dumps(template, ensure_ascii=False, indent=2) + "\n")
    emit("glossary.json", "{}\n")
    release_readme = f"""# Український переклад для {name}

## Встановлення
1. Розпакуйте архів у будь-яку теку.
2. Скопіюйте теку `game/` до кореневої директорії гри (поруч із наявною текою `game/`).
3. Запустіть гру — українська мова вмикається автоматично.

Оригінальні файли гри не змінюються: переклад лежить лише в `game/tl/ukrainian/`.
"""
    emit("release_README.md", release_readme)
    readme = f"""# Профіль {name}

1. Відкрийте config.json і вкажіть game_dir, sdk_dir та інші шляхи до гри й Ren'Py SDK.
2. Заповніть glossary.json правилами, іменами й термінами для цієї гри.
3. Відредагуйте release_README.md (інструкція для гравця) або очистіть release_readme у config.json, щоб не додавати README до архіву.
4. Виконайте команди з профілем:
   python pipeline.py extract --profile {name}
   python pipeline.py templates --profile {name}
   python pipeline.py ui --profile {name}
   python pipeline.py translate --profile {name}
   python pipeline.py validate --profile {name}
   python pipeline.py build --profile {name}
"""
    emit("README.md", readme)
    print("init-profile:", profile)
    if skipped:
        print("init-profile: створено %d, збережено наявні %d (%s); --force перезаписує"
              % (len(created), len(skipped), ", ".join(skipped)))
    return profile


def cmd_qa_calibrate(cfg, args):
    """GPU-free judge calibration; implementation lives in qa/qa_calibrate.py."""
    from qa import qa_calibrate
    return qa_calibrate.cmd_qa_calibrate(cfg, args)


COMMANDS = {"bank": cmd_bank, "extract": cmd_extract, "templates": cmd_templates,
            "ui": cmd_ui, "scan": cmd_scan,
            "canonical": cmd_canonical, "lore": cmd_lore, "lore-audit": cmd_lore_audit,
            "translate": cmd_translate, "manifest": cmd_manifest,
            "cache-status": cmd_cache_status,
            "validate": cmd_validate, "build": cmd_build, "review": cmd_review,
            "import-review": cmd_import_review, "apply": cmd_apply,
            "qa": cmd_qa, "qa-calibrate": cmd_qa_calibrate}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="canonical: детермінована таблиця персонажів у cache/canonical.json.\n"
               "lore: перед генерацією застосовує canonical і виключає generic-мовців.\n"
               "lore-audit: детермінований GPU-free аудит lore.json (--strict → exit 1 за помилок).\n"
               "manifest: --update оновлює базовий маніфест; без прапорця — звіт build/source_changes.tsv.\n"
               "apply: застосовує manual.jsonl (і опційний TSV) до workspace без LLM.\n"
               "cache-status: статус кешу і причини інвалідації fingerprint.\n"
               "bank: спільний банк перекладів (мінімальний запис en/uk/gender); --update "
               "зливає tl профілю (пари з власними назвами відсіюються), --prune видаляє "
               "довгі профільні рядки за translation_bank_filter (--report FILE — TSV "
               "видалених; потрібен увімкнений фільтр), --out перевизначає шлях банку; "
               "translate вживає банк точними збігами (з перевіркою роду) та "
               "few-shot-прикладами в промпті.\n"
               "translate: детермінований gate кандидатів (interpolations, forbidden_uk, "
               "speaker_gender, max_line_chars) — невалідні рядки йдуть у повтор із note.\n"
               "translate (quality_loop.enabled): після файлу — цикл суддя→редактор→"
               "переоцінка до min_ok; вердикти в кеші qa_judgements.jsonl (спільний з "
               "qa); опції editor_max_tokens/judge_max_tokens (0 = успадкувати), "
               "include_manual/include_cache_hits, edit_retries.\n"
               "qa: scan → technical → judge → repair з одним звітом build/qa_report.json; "
               "--selective судить лише знахідки сканерів + --control-sample N.\n"
               "qa-calibrate: GPU-free калібрування LLM-судді: --make-sample N або "
               "--strata major=100,minor=100,ok=100 (стратифіковано за вердиктом судді, "
               "вага = частка страти в популяції/вибірка; застарілі prompt_sha ігноруються, "
               "--allow-stale — брати їх) створює build/qa_gold_sample.tsv; заповнені "
               "human_* колонки → --gold FILE дає плутанину/F1/FP-FN, зважені метрики й "
               "розбив по стратах (--out-json).")
    p.add_argument("command", choices=list(COMMANDS) + ["all", "init-profile"])
    p.add_argument("--config", default=str(ROOT / "config.json"))
    p.add_argument("--profile", help="назва профілю з profiles/<name>/config.json або profiles/<name>.json")
    p.add_argument("--only", action="append", help="маска файлів у tl/ukrainian, напр. step1*")
    p.add_argument("--limit", type=int, help="не більше N рядків за запуск")
    p.add_argument("--force", action="store_true",
                   help="перекласти/розпакувати заново; init-profile: перезаписати наявні файли")
    p.add_argument("--changed", action="store_true",
                   help="translate: лише файли, чиї джерела змінилися від збереженого маніфесту")
    p.add_argument("--update", action="store_true",
                   help="manifest: оновити збережений маніфест джерел; bank: злити переклади профілю в банк")
    p.add_argument("--prune", action="store_true",
                   help="bank: видалити довгі рядки банку за translation_bank_filter "
                        "(офіційні/UI-ключі та короткі розмовні рядки лишаються)")
    p.add_argument("--keys", help="лише key з FILE для translate (один key на рядок)")
    p.add_argument("--apply-tm", action="store_true",
                   help="translate: записати переклади з translation memory без LLM (за замовчуванням лише в tm_review.tsv)")
    p.add_argument("--allow-partial", action="store_true")
    p.add_argument("--out", help="файл результату: TSV для review/lore-audit/cache-status/lore, JSON для qa; bank: шлях банку")
    p.add_argument("--report", help="TSV-файл помилок validate (file, key, en, uk, reason) для import-review; bank --prune: TSV видалених рядків (en, uk, gender, words, reason)")
    p.add_argument("--strict", action="store_true", help="lore-audit: exit 1 when errors are found")
    p.add_argument("--apply", action="store_true", help="qa: застосувати прийняті правки repair")
    p.add_argument("--generate", action="store_true", help="qa: згенерувати UK для rejected-кандидатів")
    p.add_argument("--dry-run", action="store_true", help="qa: не виконувати HTTP і не писати звіти")
    p.add_argument("--selective", action="store_true",
                   help="qa: судити лише рядки зі знахідками сканерів + контрольну вибірку")
    p.add_argument("--control-sample", type=int,
                   help="qa: розмір випадкової контрольної вибірки для --selective (типово 20)")
    p.add_argument("--backend", choices=("gemini", "local"), help="qa: backend судді (типово gemini)")
    p.add_argument("--models", help="qa: кома-список моделей судді")
    p.add_argument("--cached-models",
                   help="qa: звузити кеш судді до цих моделей (типово будь-яка модель: "
                        "кеш ключується промптом, не backend/моделлю)")
    p.add_argument("--verdicts", default="major", help="qa: вердикти для repair (типово major)")
    p.add_argument("--make-sample", type=int, metavar="N",
                   help="qa-calibrate: вибірка N перекладених рядків у TSV для ручної оцінки")
    p.add_argument("--strata",
                   help="qa-calibrate: стратифікована вибірка за вердиктом судді "
                        "(major=100,minor=100,ok=100[,unjudged=50]); замінює --make-sample")
    p.add_argument("--allow-stale", action="store_true",
                   help="qa-calibrate: використати вердикти судді з іншим prompt_sha")
    p.add_argument("--seed", type=int,
                   help="qa/qa-calibrate: seed детермінованої вибірки (типово 20261231)")
    p.add_argument("--judgements",
                   help="qa-calibrate: JSONL оцінок судді для передзаповнення вибірки")
    p.add_argument("--gold",
                   help="qa-calibrate: оцінити калібрування за золотим TSV (колонки human_*/judge_*)")
    p.add_argument("--out-json",
                   help="qa-calibrate: JSON-звіт калібрування")
    p.add_argument("file", nargs="?", help="TSV-файл для import-review, apply або ui")
    args = p.parse_args(argv)
    if args.command == "init-profile":
        if not args.file:
            p.error("init-profile потребує <name>")
        cmd_init_profile(args.file, force=args.force)
        return
    config_path = find_profile_config(args.profile) if args.profile else args.config
    args.config = str(config_path)
    cfg = load_config(config_path)
    names = ["extract", "templates", "ui", "translate", "build"] if args.command == "all" else [args.command]
    if args.command == "all" and args.force:
        die("--force із all заборонено: запускайте extract/translate окремо")
    if args.command == "translate" and args.force and args.keys:
        die("--force із --keys заборонено")
    if args.command == "translate" and args.force and not args.only:
        die("--force для translate дозволено лише разом із --only")
    for name in names:
        try:
            COMMANDS[name](cfg, args)
        except SystemExit as exc:
            # A failed translation row must not prevent an `all` run from
            # reaching build; build still enforces --allow-partial itself.
            if args.command != "all" or name != "translate" or exc.code != 2:
                raise
