"""Translation validation and Ren'Py lint integration."""
import re
import sys
from pathlib import Path

from .common import LANG, die, get_tl_language, read_text, tl_dir, write_atomic
from .extract import run_renpy
from .llm import load_manual, manual_cache_path, tl_files
from .parser import (COND, GTAG, LITERAL_BODY, TOKEN, gender_enabled,
                     new_conditional_gluing, normalize_token, paren_gender,
                     pipe_outside_ukg, player_formal, replaceable, slash_gender,
                     parse, stray_branch, tags_nest, translatable, ukg_errors,
                     ukg_reflex_errors, untagged_gender)


def write_extras(cfg):
    """Delegate font generation lazily to avoid a build/validator cycle."""
    from .build import write_extras as _write_extras
    return _write_extras(cfg)


# ---------- 6. validation and packaging ----------
def line_errors(source, current, cfg=None, speaker=None, manual=False):
    if current in ("", source):
        return []
    if not LITERAL_BODY.fullmatch(current):
        # would produce a syntax error in the .rpy, manual or not
        return ["неекрановані лапки, перенос рядка або \\ у кінці: %r" % current]
    errors = []
    if re.search(r"\]\s+[.,!?;:]", current):
        errors.append("пробіл перед пунктуацією після змінної: %s" % current)
    if COND.findall(current) != COND.findall(source):
        errors.append("змінено порядок умовних тегів: %s" % current)
    if new_conditional_gluing(source, current):
        errors.append("злиплися слова біля умовного тегу: %s" % current)
    stray = stray_branch(current)
    if stray is not None:
        errors.append("зайвий артикль/літера в гілці: %s: %s" % (stray, current))
    if gender_enabled(cfg):
        if not manual:
            slashed = slash_gender(current)
            if slashed is not None:
                errors.append("родова форма через слеш «%s» замість {ukg=...}: %s" % (slashed, current))
            parenthesised = paren_gender(current)
            if parenthesised is not None:
                errors.append("родова форма в дужках «%s» замість {ukg=...}: %s" % (parenthesised, current))
            formal = player_formal(current, source, speaker)
            if formal is not None:
                errors.append("звертання «%s» до гравця замість «ти»: %s" % (formal, current))
            leaked = untagged_gender(current)
            if leaked is not None:
                errors.append("родова форма «%s» без {ukg=...}: %s" % (leaked, current))
        for _ in ukg_errors(current):
            errors.append("некоректний {ukg=...} (треба 3 повні українські форми слова): %s" % current)
        pipe_runs = pipe_outside_ukg(current)
        if pipe_runs:
            errors.append("літеральний | поза {ukg=...}: %s" % pipe_runs[0])
        for _ in ukg_reflex_errors(current):
            errors.append("неузгоджена зворо́тність (ся/сь) у {ukg=...}: %s" % current)
    elif re.search(r"\{ukg=", current):
        errors.append("{ukg=...} використано, хоча gender.enabled=false: %s" % current)
    bare = GTAG.sub("", current)
    want = [normalize_token(t) for t in TOKEN.findall(source)]
    got = [normalize_token(t) for t in TOKEN.findall(bare)]
    lost = [t for t in want if not replaceable(t, cfg) and want.count(t) != got.count(t)]
    added = [t for t in got if got.count(t) > want.count(t)]
    rest = TOKEN.sub("", bare)
    if lost or added or re.search(r"[\[\]{}]", rest) or (tags_nest(source) and not tags_nest(current)):
        errors.append("теги/змінні не збігаються: %s" % current)
    return errors


def check_files(cfg):
    errors, empty = [], 0
    manual = load_manual(manual_cache_path(cfg)) if cfg.get("cache") else {}
    for path, rel in tl_files(cfg):
        for it in parse(read_text(path), get_tl_language(cfg))[1]:
            if it.current == "" or (it.current == it.source and translatable(it.source)):
                empty += 1
                continue
            is_manual = manual.get(it.key) == it.current
            errors.extend("%s:%d: %s" % (rel, it.line + 1, error)
                          for error in line_errors(it.source, it.current, cfg, it.speaker,
                                                   manual=is_manual))
    return errors, empty


def new_tl_lint_lines(output, lang=LANG):
    """Return lint diagnostics introduced by tl files, not inherited from game."""
    diagnostics = {}
    for line in output.splitlines():
        match = re.match(r"^(.+?):(\d+) (.*)$", line)
        if not match:
            continue
        path = match.group(1).replace("\\", "/")
        diagnostics.setdefault(path, []).append((int(match.group(2)), match.group(3)))
    prefix = "game/tl/%s/" % lang
    bad = []
    for path, entries in diagnostics.items():
        if not path.startswith(prefix):
            continue
        source_path = "game/" + path[len(prefix):]
        inherited = {message for _, message in diagnostics.get(source_path, [])}
        for number, message in entries:
            if message not in inherited:
                bad.append("%s:%d %s" % (path, number, message))
    return bad


def cmd_validate(cfg, args):
    write_extras(cfg)
    errors, empty = check_files(cfg)
    r = run_renpy(cfg, "lint")
    report = Path(cfg.get("build_dir", "build")) / "lint.txt"
    write_atomic(report, r.stdout)
    bad = new_tl_lint_lines(r.stdout, get_tl_language(cfg))
    if r.returncode or "Traceback" in r.stdout or bad:
        errors.append("lint: є проблеми, див. %s" % report)
        errors += bad[:20]
    for e in errors:
        print(e)
    print("validate: помилок %d, неперекладених рядків %d" % (len(errors), empty))
    if errors:
        sys.exit(1)
    return empty
