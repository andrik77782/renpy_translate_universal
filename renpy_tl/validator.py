"""Translation validation and Ren'Py lint integration."""
import csv
import io
import re
import sys
from pathlib import Path

from .common import LANG, die, get_tl_language, read_text, tl_dir, write_atomic
from .extract import run_renpy
from .llm import load_manual, manual_cache_path, tl_files
from .parser import (COND, GTAG, LITERAL_BODY, TOKEN, gender_enabled,
                     new_conditional_gluing, normalize_token, paren_gender,
                     pipe_outside_ukg, player_formal, replaceable, slash_gender,
                     malformed_lines, parse, stray_branch, tags_nest, ukg_errors,
                     ukg_reflex_errors, untagged_gender)


def write_extras(cfg):
    """Delegate font generation lazily to avoid a build/validator cycle."""
    from .build import write_extras as _write_extras
    return _write_extras(cfg)


# ---------- 6. validation and packaging ----------
def _warning_allowlist(cfg):
    """Return verified warning keys from config, ignoring malformed values."""
    value = cfg.get("warning_allowlist", []) if isinstance(cfg, dict) else []
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str)}


def line_diagnostics(source, current, cfg=None, speaker=None, manual=False):
    """Return (errors, warnings) for one filled translation.

    Errors mean broken .rpy syntax or Ren'Py tags/interpolations and must stop
    build.  Warnings are gender-consistency heuristics which can be false
    positives and therefore never stop build.
    """
    if current in ("", source):
        return [], []
    if not LITERAL_BODY.fullmatch(current):
        # would produce a syntax error in the .rpy, manual or not
        return ["неекрановані лапки, перенос рядка або \\ у кінці: %r" % current], []
    errors = []
    warnings = []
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
                warnings.append("родова форма через слеш «%s» замість {ukg=...}: %s" % (slashed, current))
            parenthesised = paren_gender(current)
            if parenthesised is not None:
                warnings.append("родова форма в дужках «%s» замість {ukg=...}: %s" % (parenthesised, current))
            formal = player_formal(current, source, speaker)
            if formal is not None:
                warnings.append("звертання «%s» до гравця замість «ти»: %s" % (formal, current))
            leaked = untagged_gender(current)
            if leaked is not None:
                warnings.append("родова форма «%s» без {ukg=...}: %s" % (leaked, current))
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
    return errors, warnings


def line_hard_errors(source, current, cfg=None, speaker=None, manual=False):
    """Return only errors which must reject a translation row."""
    return line_diagnostics(source, current, cfg, speaker, manual)[0]


def line_errors(source, current, cfg=None, speaker=None, manual=False):
    """Backward-compatible combined list (errors followed by warnings)."""
    errors, warnings = line_diagnostics(source, current, cfg, speaker, manual)
    return errors + warnings


def check_files(cfg, rows=None, warnings=None):
    """Return (errors, empty). Verified gender warnings go to optional list.

    When rows is a list, append one dict per failing line (hard errors only).
    """
    errors, empty = [], 0
    allowlist = _warning_allowlist(cfg)
    manual = load_manual(manual_cache_path(cfg)) if cfg.get("cache") else {}
    lang = get_tl_language(cfg)
    for path, rel in tl_files(cfg):
        text = read_text(path)
        errors.extend("%s:%d: %s" % (rel, no, msg)
                      for no, msg in malformed_lines(text, lang))
        for it in parse(text, lang)[1]:
            if it.current == "":
                empty += 1
                continue
            is_manual = manual.get(it.key) == it.current
            found_errors, found_warnings = line_diagnostics(
                it.source, it.current, cfg, it.speaker, manual=is_manual)
            errors.extend("%s:%d: %s" % (rel, it.line + 1, error)
                          for error in found_errors)
            if found_errors and rows is not None:
                rows.append({"file": rel, "key": it.key, "en": it.source,
                             "uk": it.current, "reason": "; ".join(found_errors)})
            if warnings is not None:
                for warning in found_warnings:
                    if it.key in allowlist:
                        continue
                    warnings.append("%s:%d: %s" % (rel, it.line + 1, warning))
    return errors, empty


REPORT_FIELDS = ["file", "key", "en", "uk", "reason"]


def write_error_report(filename, rows):
    """Write validate errors as TSV compatible with import-review/apply."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=REPORT_FIELDS, delimiter="\t",
                            lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    write_atomic(Path(filename), buf.getvalue())
    print("validate: звіт %s (рядків: %d)" % (filename, len(rows)))


def new_tl_lint_lines(output, lang=LANG):
    """Return lint diagnostics introduced by tl files, not inherited from game."""
    diagnostics = {}
    for line in output.splitlines():
        match = re.match(r'^File "([^"]+)", line (\d+): (.*)$', line)
        if match:
            path, number, message = match.groups()
        else:
            match = re.match(r"^(.+?):(\d+) (.*)$", line)
            if not match:
                continue
            path, number, message = match.groups()
        path = path.replace("\\", "/")
        if path.startswith("game/"):
            path = path[len("game/"):]
        diagnostics.setdefault(path, []).append((int(number), message))
    prefix = "tl/%s/" % lang
    bad = []
    for path, entries in diagnostics.items():
        if not path.startswith(prefix):
            continue
        source_path = path[len(prefix):]
        inherited = {message for _, message in diagnostics.get(source_path, [])}
        for number, message in entries:
            if message not in inherited:
                bad.append("game/%s:%d %s" % (path, number, message))
    return bad


def cmd_validate(cfg, args):
    write_extras(cfg)
    rows = []
    warnings = []
    errors, empty = check_files(cfg, rows, warnings)
    report_file = getattr(args, "report", None)
    if report_file:
        write_error_report(report_file, rows)
    r = run_renpy(cfg, "lint", "--error-code", "--no-orphan-tl")
    report = Path(cfg.get("build_dir", "build")) / "lint.txt"
    write_atomic(report, r.stdout)
    bad = new_tl_lint_lines(r.stdout, get_tl_language(cfg))
    if r.returncode or "Traceback" in r.stdout or bad:
        errors.append("lint: є проблеми, див. %s" % report)
        errors += bad[:20]
    for e in errors:
        print(e)
    for w in warnings:
        print("ПОПЕРЕДЖЕННЯ: " + w)
    print("validate: помилок %d, попереджень %d, неперекладених рядків %d"
          % (len(errors), len(warnings), empty))
    if errors:
        sys.exit(1)
    return empty
