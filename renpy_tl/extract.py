"""Workspace extraction, Ren'Py templates, and interface-string collection."""
import csv
import fnmatch
import io
import pickle
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import ui_scan

from .common import LANG, die, get_tl_language, read_text, tl_dir, write_atomic
from .parser import translatable

# ---------- 1. extraction ----------
class SafeUnpickler(pickle.Unpickler):
    """RPA index is a pickle from a third party: forbid arbitrary classes."""
    def find_class(self, module, name):
        if (module, name) == ("_codecs", "encode"):
            import codecs
            return codecs.encode
        if module in ("__builtin__", "builtins") and name == "bytes":
            return bytes
        raise pickle.UnpicklingError("заборонений об'єкт %s.%s" % (module, name))


def extract_rpa(archive, dest, lang=LANG):
    dest = dest.resolve()
    with open(archive, "rb") as f:
        head = f.readline().split()
        if not head or head[0] not in (b"RPA-3.0", b"RPA-2.0"):
            die("%s: невідомий формат архіву" % archive.name)
        offset = int(head[1], 16)
        key = 0
        if head[0] == b"RPA-3.0":
            for part in head[2:]:
                key ^= int(part, 16)
        f.seek(offset)
        index = SafeUnpickler(io.BytesIO(zlib.decompress(f.read())),
                              encoding="latin-1").load()
        extracted = 0
        for name, chunks in index.items():
            target = (dest / name).resolve()
            if dest not in target.parents:
                die("небезпечний шлях в архіві: %r" % name)
            parts = name.replace("\\", "/").split("/")
            if len(parts) >= 2 and tuple(part.lower() for part in parts[:2]) == ("tl", lang):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as out:
                for chunk in chunks:
                    off, length = chunk[0] ^ key, chunk[1] ^ key
                    prefix = chunk[2] if len(chunk) > 2 else b""
                    if isinstance(prefix, str):
                        prefix = prefix.encode("latin-1")
                    out.write(prefix)
                    f.seek(off)
                    left = length - len(prefix)
                    while left > 0:
                        block = f.read(min(left, 1 << 20))
                        if not block:
                            die("пошкоджений архів %s" % archive.name)
                        out.write(block)
                        left -= len(block)
            extracted += 1
    return extracted


def sdk_python(cfg):
    exe = cfg["sdk_dir"] / "lib" / "py3-windows-x86_64" / "python.exe"
    return str(exe) if exe.exists() else sys.executable


def cmd_extract(cfg, args):
    src = cfg["game_dir"] / "game"
    ws = cfg["workspace"].resolve()
    if not src.is_dir():
        die("не знайдено %s" % src)
    game = cfg["game_dir"].resolve()
    if ws == game or game in ws.parents or ws in game.parents:
        die("workspace має бути окремо від теки гри")
    dest = ws / "game"
    marker = ws / ".extracted"
    if marker.exists() and not args.force:
        print("extract: вже зроблено (--force щоб повторити)")
        return
    if args.force and dest.exists():
        for p in dest.iterdir():
            if p.name == "tl":
                continue
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()
    dest.mkdir(parents=True, exist_ok=True)
    for archive in sorted(src.rglob("*.rpa")):
        print("  %s: %d файлів" % (archive.name, extract_rpa(archive, dest, get_tl_language(cfg))))
    # loose files override archived ones, as in Ren'Py
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if p.is_file() and p.suffix.lower() != ".rpa" and rel.parts[0] not in ("saves", "cache"):
            if rel.parts[:2] == ("tl", get_tl_language(cfg)):
                continue  # never overwrite our translations with an installed patch
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest / rel)
    orphans = [p for p in dest.rglob("*.rpyc")
               if "tl" not in p.relative_to(dest).parts
               and not p.with_suffix(".rpy").exists()]
    if orphans:
        tool = cfg.get("unrpyc")
        if not tool or not tool.exists():
            die("%d файлів .rpyc без .rpy: вкажіть шлях до unrpyc.py у config.json" % len(orphans))
        for i in range(0, len(orphans), 50):
            try:
                subprocess.run(
                    [sdk_python(cfg), str(tool)] + [str(p) for p in orphans[i:i + 50]],
                    check=True, stdin=subprocess.DEVNULL,
                    timeout=cfg.get("renpy_timeout", 1800),
                )
            except subprocess.TimeoutExpired:
                die("unrpyc не завершився за %s секунд" % cfg.get("renpy_timeout", 1800))
        left = [p for p in orphans if not p.with_suffix(".rpy").exists()]
        if left:
            die("unrpyc не декомпілював %d файлів, напр. %s" % (len(left), left[0]))
    write_atomic(marker, "ok\n")
    print("extract: готово")


# ---------- 2. templates ----------
def run_renpy(cfg, *args):
    launcher = cfg["sdk_dir"] / "renpy.py"
    if not launcher.exists():
        die("не знайдено %s" % launcher)
    timeout = cfg.get("renpy_timeout", 1800)
    try:
        return subprocess.run(
            [sdk_python(cfg), str(launcher), str(cfg["workspace"])] + list(args),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            universal_newlines=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        die("Ren'Py command timed out after %s seconds: %s" % (timeout, " ".join(args)))


def cmd_templates(cfg, args):
    # Ren'Py only appends missing blocks, existing translations stay.
    r = run_renpy(cfg, "translate", get_tl_language(cfg), "--empty")
    print(r.stdout.strip())
    if r.returncode or not tl_dir(cfg).is_dir():
        die("Ren'Py не згенерував шаблони")
    print("templates: %d файлів" % len(list(tl_dir(cfg).rglob("*.rpy"))))


# ---------- 2b. interface strings missed by `renpy translate` ----------
UI_FILE = "ui_strings.rpy"
DATA_SUFFIXES = (".json", ".txt", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".ini")


def known_strings(cfg):
    """Every `old` already present in tl: Ren'Py refuses to start on a duplicate."""
    known = set()
    for path in tl_dir(cfg).rglob("*.rpy"):
        for m, _, before in ui_scan.literals(read_text(path)):
            if before.strip() == "old":
                known.add(ui_scan.decode(m.group("q"), m.group("body")))
    return known


def tsv_cell(value):
    return value.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def cmd_ui(cfg, args):
    game = Path(cfg["workspace"]) / "game"
    if not tl_dir(cfg).is_dir():
        die("немає %s, спершу виконайте templates" % tl_dir(cfg))
    found, data_files, compiled = {}, [], 0
    skip = cfg.get("ui_skip", [])
    rank = {"auto": 0, "review": 1, "blocked": 2}
    for path in sorted(game.rglob("*")):
        rel = path.relative_to(game)
        if (not path.is_file() or rel.parts[0] in ("tl", "saves", "cache")
                or any(fnmatch.fnmatch(rel.as_posix(), g) for g in skip)):
            continue
        suffix = path.suffix.lower()
        if suffix in DATA_SUFFIXES:
            data_files.append(rel.as_posix())
        elif suffix == ".rpymc" and not path.with_suffix(".rpym").exists():
            compiled += 1
        elif suffix in (".rpy", ".rpym") or path.name.endswith("_ren.py"):
            text = read_text(path).replace("\r\n", "\n")
            for value, line, confidence, code in ui_scan.scan(text):
                if not translatable(ui_scan.escape(value)):
                    continue
                row = found.get(value)
                if row is None or rank[confidence] < rank[row[0]]:
                    found[value] = (confidence, "%s:%d" % (rel.as_posix(), line), code)

    known = known_strings(cfg)
    new = {v: row for v, row in found.items() if v not in known}
    add = [v for v, row in new.items() if row[0] == "auto"]

    build_dir = Path(cfg.get("build_dir", "build"))
    report = build_dir / "ui_review.tsv"
    if args.file:
        # rows the person marked with 1 in the first column
        with open(args.file, encoding="utf-8-sig", newline="") as f:
            marked = [r for r in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
                      if len(r) >= 3 and r[0].strip() == "1"]
        places = {r[1] for r in marked}, {r[2] for r in marked}
        add += [v for v, row in new.items() if row[0] == "review"
                and row[1] in places[0] and tsv_cell(ui_scan.escape(v)) in places[1]]
    else:
        rows = ["take\tplace\ttext\tcode"]
        rows += ["\t".join(("", row[1], tsv_cell(ui_scan.escape(v)), tsv_cell(row[2])))
                 for v, row in new.items() if row[0] == "review"]
        write_atomic(report, "\n".join(rows) + "\n")

    if add:
        target = tl_dir(cfg) / UI_FILE
        text = read_text(target) if target.exists() else ""
        out = ["translate %s strings:" % get_tl_language(cfg), ""]
        for v in add:
            out += ["    # %s" % new[v][1], '    old "%s"' % ui_scan.escape(v), '    new ""', ""]
        write_atomic(target, (text.rstrip() + "\n\n" if text else "") + "\n".join(out))

    print("ui: знайдено %d, вже є в tl %d, додано в %s: %d, на вичитку: %d"
          % (len(found), len(found) - len(new), UI_FILE, len(add),
             sum(1 for v, r in new.items() if r[0] == "review" and v not in add)))
    if not args.file:
        print("ui: вичитка: %s" % report)
    blocked = ["\t".join((row[1], tsv_cell(ui_scan.escape(v)), tsv_cell(row[2])))
               for v, row in new.items() if row[0] == "blocked"]
    if blocked:
        listing = build_dir / "ui_blocked.tsv"
        write_atomic(listing, "\n".join(blocked) + "\n")
        print("ui: %d рядків з .format() або + не перекладуться через old/new: %s"
              % (len(blocked), listing))
    if data_files:
        listing = build_dir / "ui_data_files.txt"
        write_atomic(listing, "\n".join(data_files) + "\n")
        print("ui: %d файлів даних не розбиралися, перелік: %s" % (len(data_files), listing))
    if compiled:
        print("ui: увага, %d файлів .rpymc без .rpym не перевірені" % compiled)
