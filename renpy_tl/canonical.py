"""Deterministic character canonical table and lore-card normalization."""
import ast
import json
import re
from pathlib import Path

from .common import read_text, write_atomic


# Labels which denote a role rather than a person with a stable identity.
# Keep this list deliberately broad: unknown role labels are cheap to add in a
# profile through canonical.generic_labels.
GENERIC_LABELS = frozenset({
    "???", "??", "...", "unknown", "unnamed", "anonymous",
    "guard", "other guard", "left guard", "right guard", "citizen",
    "bandit", "man", "young man", "old man", "woman", "girl",
    "other girl", "crowd", "slave", "slave trader", "worker",
    "settlement worker", "merchant", "raider", "raider thug",
    "raider trash", "raider girl", "decayed", "mutant", "medic",
    "prisoner", "spectator", "audience", "thug", "butcher", "hostess",
    "master?", "master", "peasant", "villager", "soldier", "child",
    "boy", "old woman", "young woman", "stranger", "traveler",
    "traveller", "trader", "shopkeeper", "innkeeper", "beggar",
})

_DEFINE_RE = re.compile(
    r"\bdefine\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*Character\s*\(",
    re.IGNORECASE,
)
_DEFAULT_RE = re.compile(
    r"\bdefault\s+((?:persistent\.)?[A-Za-z_][A-Za-z0-9_]*)\s*=\s*"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')",
    re.IGNORECASE,
)
_SUFFIX_RE = re.compile(r"\s+\((?:whispering|thinking)\)\s*$", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"^\[([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\]$")


def _normal_label(value):
    return " ".join(str(value).strip().casefold().split())


def _strip_suffix(value):
    value = str(value or "").strip()
    while True:
        stripped = _SUFFIX_RE.sub("", value).strip()
        if stripped == value:
            return value
        value = stripped


def _closing_paren(text, opening):
    """Find the closing parenthesis, ignoring strings and nested calls."""
    depth = 0
    quote = None
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def _first_argument(arguments):
    """Return the first top-level argument of a Character call."""
    depth = 0
    quote = None
    escaped = False
    for index, char in enumerate(arguments):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            return arguments[:index]
    return arguments


def _parse_literal(value):
    """Parse a Python/Ren'Py string literal, including _('...') form."""
    value = value.strip()
    if re.match(r"^_{1,2}\s*\(", value):
        opening = value.find("(")
        closing = _closing_paren(value, opening)
        if closing is not None:
            value = value[opening + 1:closing].strip()
    if len(value) < 2 or value[0] not in "\"'":
        return None
    try:
        parsed = ast.literal_eval(value)
    except (SyntaxError, ValueError):
        return None
    return parsed if isinstance(parsed, str) else None


def _declarations(text):
    for match in _DEFINE_RE.finditer(text):
        opening = match.end() - 1
        closing = _closing_paren(text, opening)
        if closing is None:
            continue
        yield match.group(1), text[opening + 1:closing]


def _defaults(texts):
    values = {}
    for text in texts:
        for match in _DEFAULT_RE.finditer(text):
            value = _parse_literal(match.group(2))
            if value is not None:
                values[match.group(1)] = value
    return values


def _resolve_placeholder(name, defaults):
    match = _PLACEHOLDER_RE.fullmatch(name.strip())
    if not match:
        return name
    variable = match.group(1)
    short = variable.rsplit(".", 1)[-1]
    return defaults.get(variable, defaults.get(short, name))


def _gender(code, glossary):
    speaker_gender = (glossary or {}).get("speaker_gender", {})
    if not isinstance(speaker_gender, dict):
        return ""
    females = speaker_gender.get("f", [])
    males = speaker_gender.get("m", [])
    females = females if isinstance(females, (list, tuple, set, frozenset)) else []
    males = males if isinstance(males, (list, tuple, set, frozenset)) else []

    def contains(values, value):
        return value in values

    if contains(females, code):
        return "f"
    if contains(males, code):
        return "m"
    # Variants such as Zw/Zt/Aw usually inherit the base character's gender.
    if len(code) > 1 and code[-1] in "wt":
        base = code[:-1]
        if contains(females, base):
            return "f"
        if contains(males, base):
            return "m"
    return ""


def _glossary_names(glossary):
    """Return Ukrainian display names for speaker codes from glossary cards."""
    characters = glossary.get("characters") if isinstance(glossary, dict) else None
    if not isinstance(characters, dict):
        return {}
    names = {}
    for key in sorted(characters, key=str):
        value = characters[key]
        if not isinstance(value, str):
            continue
        if " — " in value:
            prefix = value.split(" — ", 1)[0]
        else:
            prefix = value.split(";", 1)[0]
        cut = len(prefix)
        for delimiter in (",", "(", "«", "—", "–"):
            index = prefix.find(delimiter)
            if index >= 0:
                cut = min(cut, index)
        name = prefix[:cut].strip()
        for code in str(key).split(","):
            code = code.strip()
            if code:
                names[code] = name
    return names


def _generic_label_set(extra_labels=None):
    labels = {_normal_label(label) for label in GENERIC_LABELS}
    if isinstance(extra_labels, dict):
        extra_labels = extra_labels.keys()
    if isinstance(extra_labels, str):
        extra_labels = [extra_labels]
    for label in extra_labels or ():
        labels.add(_normal_label(label))
    return labels


def _is_generic(name, extra_labels=None):
    label = _normal_label(_strip_suffix(name))
    if not label or label in _generic_label_set(extra_labels):
        return True
    # Numbered role labels (Guard 1, Citizen 2, ...) are generic as well.
    base = re.sub(r"\s+\d+$", "", label)
    return bool(base) and base != label and _normal_label(base) in _generic_label_set(extra_labels)


def _game_dir(cfg):
    workspace = cfg.get("workspace")
    if workspace:
        candidate = Path(workspace) / "game"
        if candidate.is_dir():
            return candidate
    game_dir = cfg.get("game_dir")
    return Path(game_dir) if game_dir else None


def scan_canonical(game_dir, glossary=None, generic_labels=None):
    """Scan all game .rpy files and return a stable code -> metadata dict."""
    if game_dir is None or not Path(game_dir).is_dir():
        return {}
    if glossary is None:
        glossary = {}
    elif not isinstance(glossary, dict):
        try:
            glossary = json.loads(read_text(glossary))
        except (OSError, ValueError, TypeError):
            glossary = {}
    if not isinstance(glossary, dict):
        glossary = {}
    glossary_names = _glossary_names(glossary)
    root = Path(game_dir)
    paths = []
    for path in root.rglob("*.rpy"):
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if any(part.casefold() == "tl" for part in relative.parts):
            continue
        paths.append((relative.as_posix(), path))
    paths.sort(key=lambda item: item[0].casefold())
    texts = []
    for _, path in paths:
        try:
            texts.append(path.read_text(encoding="utf-8-sig", errors="replace"))
        except OSError:
            texts.append("")
    defaults = _defaults(texts)
    result = {}
    for (relative, _), text in zip(paths, texts):
        for code, arguments in _declarations(text):
            if code in result:
                continue
            argument = _first_argument(arguments).strip()
            if not argument or argument == "None":
                name, kind = "", "narrator"
                is_literal = True
            else:
                literal_value = _parse_literal(argument)
                if literal_value is not None:
                    name = literal_value
                    is_literal = True
                else:
                    name = argument
                    is_literal = False
                name = _resolve_placeholder(_strip_suffix(name), defaults)
                name = _strip_suffix(name)
                kind = "narrator" if name == "" else (
                    "generic" if _is_generic(name, generic_labels) else "named"
                )
            result[code] = {
                "name": name,
                "name_uk": glossary_names.get(code, ""),
                "literal": is_literal,
                "kind": kind,
                "gender": _gender(code, glossary),
                "source": relative,
            }
    return {code: result[code] for code in sorted(result)}


def canonical_path(cfg):
    cache = cfg.get("cache")
    base = Path(cache).parent if cache else Path(cfg.get("build_dir", "build"))
    return base / "canonical.json"


def build_canonical(cfg, glossary=None, force=False):
    """Regenerate cache/canonical.json atomically; scanning is cheap and deterministic."""
    del force  # The table is always rebuilt so glossary gender changes are not stale.
    extra_labels = (cfg.get("canonical") or {}).get("generic_labels")         if isinstance(cfg.get("canonical"), dict) else None
    table = scan_canonical(_game_dir(cfg), glossary, generic_labels=extra_labels)
    write_atomic(canonical_path(cfg), json.dumps(
        table, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return table


def load_canonical(cfg, glossary=None):
    path = canonical_path(cfg)
    if path.is_file():
        try:
            data = json.loads(read_text(path))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return build_canonical(cfg, glossary=glossary)


def canonical_entry_for_key(code, canonical):
    """Find a code, including the variants grouped in one lore card key."""
    if not isinstance(canonical, dict):
        return None
    if code in canonical and isinstance(canonical[code], dict):
        return canonical[code]
    for part in str(code).split(","):
        part = part.strip()
        if part in canonical and isinstance(canonical[part], dict):
            return canonical[part]
    return None


def apply_canonical_entry(code, entry, canonical, generic_template=None):
    """Return a card with deterministic name/generic fields applied."""
    if not isinstance(entry, dict):
        return entry
    result = dict(entry)
    if result.get("manual") is True:
        return result
    canonical_entry = canonical_entry_for_key(code, canonical)
    if not canonical_entry:
        return result
    kind = canonical_entry.get("kind")
    if kind == "narrator":
        return result
    name = str(canonical_entry.get("name") or "").strip()
    name_uk = str(canonical_entry.get("name_uk") or "").strip()
    literal = bool(canonical_entry.get("literal"))
    gender = str(canonical_entry.get("gender") or "").strip()
    gender_uk = {"f": "жіноча", "m": "чоловіча"}.get(gender, gender)
    if kind == "generic":
        base = name_uk or name or "Безіменний мовець"
        if not re.search(r"\(безіменний\)\s*$", base, re.IGNORECASE):
            base += " (безіменний)"
        template = {
            "uk": base,
            "title": "",
            "gender": gender_uk or "за контекстом",
            "role": "безіменний мовець (загальний код)",
            "relations": "",
            "address_to": "",
            "voice": "",
            "notes": "Загальний код мовця; у різних сценах це різні персонажі. Не приписувати конкретну біографію.",
            "source": "canonical",
            "manual": False,
        }
        if isinstance(generic_template, dict):
            template.update(generic_template)
        return template
    if kind == "named":
        display = name_uk or (name if literal else "")
        if display:
            result["uk"] = display
        if gender in ("f", "m"):
            result["gender"] = gender_uk
    return result


def apply_canonical(characters, canonical):
    """Apply canonical metadata to every card without mutating the input."""
    if not isinstance(characters, dict):
        return characters
    return {key: apply_canonical_entry(key, entry, canonical)
            for key, entry in characters.items()}


def _profile_glossary(cfg):
    if not cfg.get("glossary"):
        return {}
    try:
        value = json.loads(read_text(cfg["glossary"]))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def cmd_canonical(cfg, args):
    table = build_canonical(cfg, _profile_glossary(cfg),
                            force=getattr(args, "force", False))
    counts = {kind: sum(1 for entry in table.values() if entry.get("kind") == kind)
              for kind in ("named", "generic", "narrator")}
    print("canonical: кодів %d, named %d, generic %d, narrator %d → %s"
          % (len(table), counts["named"], counts["generic"], counts["narrator"],
             canonical_path(cfg)))
    return table
