"""Shared configuration, filesystem, and error helpers."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANG = "ukrainian"
RATE_LIMIT_WAIT = 30
_last_request = time.monotonic()


def die(msg):
    sys.exit("ПОМИЛКА: " + msg)


def load_config(path):
    path = Path(path).resolve()
    if not path.exists():
        die("немає файлу конфігурації %s" % path)
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    base = path.parent
    for key in ("game_dir", "sdk_dir", "workspace", "cache", "glossary",
                "lore", "fonts_dir", "build_dir", "unrpyc", "test_game_dir",
                "release_readme", "uk_terms", "translation_memory",
                "translation_bank"):
        if cfg.get(key):
            p = Path(cfg[key])
            cfg[key] = p if p.is_absolute() else base / p
    spellcheck = cfg.get("spellcheck")
    if isinstance(spellcheck, dict) and spellcheck.get("dict_dir"):
        p = Path(spellcheck["dict_dir"])
        spellcheck["dict_dir"] = str(p if p.is_absolute() else base / p)
    return cfg


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), time.time_ns()))
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 4:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.2)


def read_text(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return f.read()


def get_tl_language(cfg):
    return cfg.get("tl_language", "ukrainian")


def tl_dir(cfg):
    return Path(cfg["workspace"]) / "game" / "tl" / get_tl_language(cfg)
