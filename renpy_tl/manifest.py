"""SHA-256 manifest of game sources and changed-source reports."""
import csv
import hashlib
import io
import json
from pathlib import Path

from .common import die, read_text, write_atomic

MANIFEST_VERSION = 1
SOURCE_SUFFIXES = (".rpy", ".rpym")
_SKIPPED_ROOTS = ("tl", "saves", "cache")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def manifest_path(cfg):
    """Return the source-manifest path next to the translation cache."""
    if not cfg.get("cache"):
        die("manifest: у конфігурації відсутній cache")
    return Path(cfg["cache"]).parent / "source_manifest.json"


def source_root(cfg):
    """Return workspace/game, requiring an extracted game."""
    root = Path(cfg["workspace"]) / "game"
    if not root.is_dir():
        die("немає теки джерел %s; виконайте extract" % root)
    return root


def iter_sources(cfg):
    """Return sorted (relative POSIX path, path) pairs for source scripts."""
    root = source_root(cfg)
    sources = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if rel.parts[0] in _SKIPPED_ROOTS:
            continue
        if path.suffix.lower() not in SOURCE_SUFFIXES:
            continue
        if path.name.endswith("_ren.py"):
            continue
        sources.append((rel.as_posix(), path))
    return sorted(sources, key=lambda item: item[0])


def sha256_file(path):
    """Hash a file in binary blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def compute_manifest(cfg):
    """Compute a deterministic versioned source manifest."""
    files = {rel: sha256_file(path) for rel, path in iter_sources(cfg)}
    return {"version": MANIFEST_VERSION, "files": dict(sorted(files.items()))}


def load_manifest(path):
    """Load and validate a manifest; return None when it does not exist."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(read_text(path))
    except (OSError, UnicodeError, ValueError):
        die("некоректний маніфест джерел %s" % path)
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        die("некоректний маніфест джерел %s" % path)
    files = data.get("files")
    if not isinstance(files, dict):
        die("некоректний маніфест джерел %s" % path)
    for value in files.values():
        if (not isinstance(value, str) or not value
                or any(char not in _HEX_DIGITS for char in value)):
            die("некоректний маніфест джерел %s" % path)
    return data


def write_manifest(path, data):
    """Atomically write only the version and sorted files mapping."""
    files = data["files"]
    payload = {"version": MANIFEST_VERSION, "files": dict(sorted(files.items()))}
    write_atomic(Path(path), json.dumps(payload, ensure_ascii=False, indent=2,
                                       sort_keys=False) + "\n")


def diff_manifests(old, new):
    """Return sorted added, changed and removed relative paths."""
    old_keys, new_keys = set(old), set(new)
    added = sorted(new_keys - old_keys)
    removed = sorted(old_keys - new_keys)
    changed = sorted(key for key in old_keys & new_keys if old[key] != new[key])
    return {"added": added, "changed": changed, "removed": removed}


def changed_sources(cfg):
    """Return added/changed source paths relative to the saved manifest."""
    saved = load_manifest(manifest_path(cfg))
    if saved is None:
        die("немає маніфесту джерел; створіть базовий маніфест: manifest --update")
    current = compute_manifest(cfg)
    diff = diff_manifests(saved["files"], current["files"])
    return sorted(diff["added"] + diff["changed"])


def cmd_manifest(cfg, args):
    """Update the saved manifest or write a source-change TSV report."""
    path = manifest_path(cfg)
    if getattr(args, "update", False):
        old = load_manifest(path)
        current = compute_manifest(cfg)
        old_files = old["files"] if old is not None else {}
        diff = diff_manifests(old_files, current["files"])
        write_manifest(path, current)
        print("manifest: оновлено, файлів %d (додано %d, змінено %d, видалено %d)"
              % (len(current["files"]), len(diff["added"]), len(diff["changed"]),
                 len(diff["removed"])))
        if old is None:
            print("manifest: базовий маніфест створено")
        return 0

    old = load_manifest(path)
    if old is None:
        die("немає маніфесту джерел; створіть базовий маніфест: manifest --update")
    current = compute_manifest(cfg)
    diff = diff_manifests(old["files"], current["files"])
    old_files, new_files = old["files"], current["files"]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
    writer.writerow(["status", "file", "old_sha256", "new_sha256"])
    for status in ("added", "changed", "removed"):
        for rel in diff[status]:
            writer.writerow([status, rel, old_files.get(rel, ""), new_files.get(rel, "")])
    report = Path(cfg.get("build_dir", "build")) / "source_changes.tsv"
    write_atomic(report, buffer.getvalue())
    print("manifest: змінено %d, додано %d, видалено %d -> %s"
          % (len(diff["changed"]), len(diff["added"]), len(diff["removed"]), report))
    return 0
