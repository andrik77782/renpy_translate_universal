"""Font/autostart generation and release archive packaging."""
import fnmatch
import json
import os
import shutil
import zipfile
from pathlib import Path

from .common import ROOT, die, get_tl_language, read_text, tl_dir, write_atomic
from .llm import apply, tl_files
from .parser import get_generated_files, gender_rpy, parse
from .validator import cmd_validate

# ---------- 5. fonts and autostart ----------
FACES = {"Regular": (False, False), "Bold": (True, False),
         "Italic": (False, True), "BoldItalic": (True, True)}


def write_extras(cfg):
    base, game = tl_dir(cfg), Path(cfg["workspace"]) / "game"
    lang = get_tl_language(cfg)
    dest = base / "fonts"
    dest.mkdir(parents=True, exist_ok=True)
    fonts_options = cfg.get("fonts", {})
    fonts_enabled = (fonts_options.get("enabled", True)
                     if isinstance(fonts_options, dict) else True)
    fonts_dir = cfg.get("fonts_dir")
    fonts_dir = Path(fonts_dir) if fonts_dir else ROOT / "assets" / "fonts"
    font_files = []
    if fonts_enabled and fonts_dir.is_dir():
        font_files = sorted(
            (p for p in fonts_dir.iterdir()
             if p.is_file() and p.suffix.lower() in (".ttf", ".otf")),
            key=lambda p: p.name.lower(),
        )
    for src in font_files:
        shutil.copy2(src, dest / src.name)
    for src in (fonts_dir / "OFL.txt", ROOT / "assets" / "fonts" / "OFL.txt"):
        if src.is_file():
            shutil.copy2(src, dest / src.name)
            break
    terms = cfg.get("uk_terms")
    if terms:
        terms = Path(terms)
    elif lang == "ukrainian":
        terms = ROOT / "assets" / "tl" / "uk_terms.rpy"
    else:
        terms = None
    if terms is not None and terms.is_file():
        shutil.copy2(terms, base / "uk_terms.rpy")
    keep = cfg.get("keep_fonts", [])
    originals = {"DejaVuSans.ttf"}
    for p in game.rglob("*"):
        rel = p.relative_to(game).as_posix()
        if p.suffix.lower() in (".ttf", ".otf") and not rel.startswith("tl/"):
            originals.add(rel)
    originals = sorted(f for f in originals if not any(fnmatch.fnmatch(f, k) for k in keep))
    if not fonts_enabled or not font_files:
        print("write_extras: шрифти вимкнено або не знайдено; використовується мінімальний fonts.rpy")
        out = ["# No replacement fonts configured."]
    else:
        montserrat = ["Montserrat-%s.ttf" % face for face in FACES]
        if all((fonts_dir / name).is_file() for name in montserrat):
            uk = "tl/%s/fonts/Montserrat-%%s.ttf" % lang
            out = ["init 999 python:", "    for _uk_old in %s:" % json.dumps(originals)]
            for face, (bold, italic) in FACES.items():
                # a file that is already bold/italic keeps that look
                if face == "Regular":
                    out.append("        _uk_name = _uk_old.lower()")
                out.append("        config.font_replacement_map[_uk_old, %s, %s] = (\n"
                           "            \"%s\" %% (((\"Bold\" if %s or \"bold\" in _uk_name else \"\")\n"
                           "            + (\"Italic\" if %s or \"italic\" in _uk_name else \"\")) or \"Regular\"), False, False)"
                           % (bold, italic, uk, bold, italic))
            out += ["", "translate %s python:" % lang]
            for var in ("text_font", "name_text_font", "interface_text_font", "button_text_font",
                        "choice_button_text_font"):
                out.append("    gui.%s = \"%s\"" % (var, uk % "Regular"))
        else:
            def select_font(bold, italic):
                matches = [
                    p for p in font_files
                    if ("bold" in p.name.lower()) == bold
                    and ("italic" in p.name.lower()) == italic
                ]
                if not matches:
                    matches = [p for p in font_files if ("bold" in p.name.lower()) == bold]
                return (matches or font_files)[0]

            regular = next(
                (p for p in font_files if "regular" in p.name.lower()),
                select_font(False, False),
            )
            out = ["init 999 python:", "    for _uk_old in %s:" % json.dumps(originals)]
            for bold, italic in ((False, False), (True, False), (False, True), (True, True)):
                chosen = select_font(bold, italic)
                font_path = "tl/%s/fonts/%s" % (lang, chosen.name)
                out.append(
                    "        config.font_replacement_map[_uk_old, %s, %s] = (%s, False, False)"
                    % (bold, italic, json.dumps(font_path, ensure_ascii=False))
                )
            out += ["", "translate %s python:" % lang]
            regular_path = "tl/%s/fonts/%s" % (lang, regular.name)
            for var in ("text_font", "name_text_font", "interface_text_font", "button_text_font",
                        "choice_button_text_font"):
                out.append("    gui.%s = %s" % (
                    var, json.dumps(regular_path, ensure_ascii=False)))
    gender_script = gender_rpy(cfg)
    gender_path = base / ("%s_gender.rpy" % lang[:2])
    if gender_script is None:
        if gender_path.exists():
            gender_path.unlink()
    else:
        write_atomic(gender_path, gender_script)
    write_atomic(base / "fonts.rpy", "\n".join(out) + "\n")
    write_atomic(base / "init_lang.rpy",
                 "init 1 python:\n    config.language = \"%s\"\n\n"
                 "init 999 python:\n    _preferences.language = \"%s\"\n" % (lang, lang))

def get_archive_name(cfg):
    return cfg.get("archive_name") or "%s_patch.zip" % get_tl_language(cfg)


def _tsv(value):
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def untranslated_rows(cfg):
    """Return (file, key, source) for rows whose translation is still empty."""
    rows, lang = [], get_tl_language(cfg)
    for path, rel in tl_files(cfg):
        _, items = parse(read_text(path), lang)
        for item in items:
            if item.current == "":
                rows.append((rel, item.key, item.source))
    return rows


def write_untranslated_report(cfg, rows=None):
    build_dir = Path(cfg.get("build_dir", "build"))
    path = build_dir / "untranslated.tsv"
    if rows is None:
        rows = untranslated_rows(cfg)
    lines = ["file\tkey\ten"]
    lines += ["\t".join((_tsv(rel), _tsv(key), _tsv(source))) for rel, key, source in rows]
    write_atomic(path, "\n".join(lines) + "\n")
    return path


def cmd_build(cfg, args):
    empty = cmd_validate(cfg, args)
    build_dir = Path(cfg.get("build_dir", "build"))
    if empty:
        if not args.allow_partial:
            die("%d порожніх рядків. Допереведіть або --allow-partial (лишаться англійською)" % empty)
        report = write_untranslated_report(cfg)
        print("build: УВАГА: %d рядків без перекладу — в архів піде англійський оригінал "
              "(--allow-partial); перелік: %s" % (empty, report))
    lang = get_tl_language(cfg)
    stage = build_dir / "game" / "tl" / lang
    if stage.exists():
        shutil.rmtree(stage)
    base = tl_dir(cfg)
    generated = get_generated_files(cfg)
    for p in base.rglob("*"):
        rel = p.relative_to(base)
        if not p.is_file() or p.suffix in (".rpyc", ".rpymc", ".tmp", ".bak"):
            continue
        out = stage / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix == ".rpy" and rel.as_posix() not in generated:
            lines, items = parse(read_text(p), get_tl_language(cfg))
            # an empty string would show a blank line in game
            text = apply(lines, items, {i.key: i.source for i in items if i.current == ""})
            write_atomic(out, text)
        else:
            shutil.copy2(p, out)
    build_dir.mkdir(parents=True, exist_ok=True)
    archive = build_dir / get_archive_name(cfg)
    release_readme = cfg.get("release_readme")
    if release_readme:
        release_readme = Path(release_readme)
        if not release_readme.is_file():
            die("немає release_readme: %s" % release_readme)
    with zipfile.ZipFile(str(archive) + ".tmp", "w", zipfile.ZIP_DEFLATED) as z:
        if release_readme:
            z.write(release_readme, "README.md")
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(build_dir).as_posix())
    os.replace(str(archive) + ".tmp", archive)
    if cfg.get("test_game_dir"):
        shutil.copytree(stage, Path(cfg["test_game_dir"]) / "game" / "tl" / lang, dirs_exist_ok=True)
    print("build:", archive)
