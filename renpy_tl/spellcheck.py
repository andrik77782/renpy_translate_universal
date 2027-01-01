"""Deterministic Ukrainian spellcheck gate (hunspell uk_UA via optional spylls).

The dictionary lives in ``assets/hunspell/uk_UA`` (uk_UA.aff + uk_UA.dic,
MPL-1.1, based on the dict_uk project) and is queried through the optional
pure-Python ``spylls`` engine (``pip install spylls``).  Everything here is
optional: without the ``spellcheck`` config section, without dictionary files
or without spylls installed every helper returns no findings and the pipeline
behaves exactly as before.

Trusted vocabulary (never reported): proper names and terms from
glossary.json (or the glossary argument), lore.json and cache/canonical.json
with naive inflection stemming, glossary do_not_translate terms and manual
``spellcheck.allow_words`` / ``spellcheck.allow_stems`` lists.  Text inside
Ren'Py tags, placeholders, URLs, escaped sequences and *sound effects* is
skipped; single letters are skipped; hyphenated tokens are looked up whole
and then part by part.
"""
import json
import re
import warnings
from pathlib import Path

TOKEN_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ'’ʼ]+(?:-[А-Яа-яЁёІіЇїЄєҐґ'’ʼ]+)*")
CYRILLIC_WORD_RE = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґ'’ʼ]+")
TAG_RE = re.compile(r"\{[^{}]*\}")
PLACEHOLDER_RE = re.compile(r"\[[^\[\]]*\]")
ESCAPE_RE = re.compile(r"\\.")
URL_RE = re.compile(r"https?://\S+")
SOUND_RE = re.compile(r"\*[^*\n]{1,60}\*")
CONTEXT_MARKER = "\nCurrent script file: "
APOSTROPHE_TRANS = str.maketrans({"’": "'", "ʼ": "'"})
FINAL_VOWELS = "аяіїуюеєоьи"
MIN_TOKEN_LETTERS = 2
MAX_STEM_EXTRA = 6

_DICTIONARY_CACHE = {}
_LOOKUP_CACHE = {}
_LEXICON_CACHE = {}


def reset_cache():
    """Drop cached dictionaries, lookups and whitelists (tests/CLI reuse)."""
    _DICTIONARY_CACHE.clear()
    _LOOKUP_CACHE.clear()
    _LEXICON_CACHE.clear()


def spellcheck_settings(cfg):
    """Normalized ``spellcheck`` config section; disabled by default."""
    raw = cfg.get("spellcheck") if isinstance(cfg, dict) else None
    if not isinstance(raw, dict):
        raw = {}
    dict_dir = raw.get("dict_dir") or ""
    return {
        "enabled": bool(raw.get("enabled")),
        "dict_dir": str(dict_dir) if dict_dir else "",
        "allow_words": raw.get("allow_words") if isinstance(raw.get("allow_words"), (list, str)) else [],
        "allow_stems": raw.get("allow_stems") if isinstance(raw.get("allow_stems"), (list, str)) else [],
    }


def load_dictionary(dict_dir):
    """Return a spylls Dictionary for ``dict_dir``, or None (cached).

    None is returned when the path is empty, the uk_UA.aff/uk_UA.dic files are
    missing or the optional ``spylls`` package cannot be imported.
    """
    if not dict_dir:
        return None
    key = str(Path(dict_dir))
    if key in _DICTIONARY_CACHE:
        return _DICTIONARY_CACHE[key]
    dictionary = None
    base = Path(key)
    aff, dic = base / "uk_UA.aff", base / "uk_UA.dic"
    if aff.is_file() and dic.is_file():
        try:
            from spylls.hunspell import Dictionary
        except Exception:
            Dictionary = None
        if Dictionary is not None:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", ResourceWarning)
                    dictionary = Dictionary.from_files(str(base / "uk_UA"))
            except Exception:
                dictionary = None
    _DICTIONARY_CACHE[key] = dictionary
    return dictionary


def _lexicon_paths(cfg):
    """Glossary, lore and canonical paths whose vocabulary is trusted."""
    paths = []
    if not isinstance(cfg, dict):
        return paths
    glossary = cfg.get("glossary")
    lore = cfg.get("lore")
    if not lore and glossary:
        lore = Path(glossary).parent / "lore.json"
    for value in (glossary, lore):
        if value:
            paths.append(Path(value))
    cache = cfg.get("cache")
    if cache:
        paths.append(Path(cache).parent / "canonical.json")
    return paths


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _glossary_dict(glossary):
    """Parse the glossary argument (dict, JSON text with context marker, path)."""
    if isinstance(glossary, dict):
        return glossary
    if isinstance(glossary, (str, Path)):
        text = str(glossary)
        if CONTEXT_MARKER in text:
            text = text.split(CONTEXT_MARKER, 1)[0]
        try:
            data = json.loads(text)
        except ValueError:
            if "\n" in text or len(text) > 4096:
                data = None
            else:
                data = _read_json(text)
        return data if isinstance(data, dict) else None
    return None


def _as_list(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _lexicon_signature(cfg, glossary):
    parts = []
    for path in _lexicon_paths(cfg):
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = None
        parts.append((str(path), mtime))
    settings = spellcheck_settings(cfg)
    parts.append(json.dumps([_as_list(settings["allow_words"]),
                             _as_list(settings["allow_stems"])],
                            ensure_ascii=False, sort_keys=True))
    if glossary is not None:
        marker = hash(glossary) if isinstance(glossary, str) else id(glossary)
        parts.append(("glossary", marker))
    return tuple(parts)


MIN_STEM_LETTERS = 3


def _stem(word):
    """Naive Ukrainian stem: drop one final vowel/soft sign (Рабія -> рабі)."""
    if len(word) - 1 >= MIN_STEM_LETTERS and word[-1] in FINAL_VOWELS:
        return word[:-1]
    return word


def allowed_lexicon(cfg, glossary=None):
    """Return (words, stems) of trusted vocabulary for this cfg/glossary."""
    signature = _lexicon_signature(cfg, glossary)
    cached = _LEXICON_CACHE.get(signature)
    if cached is not None:
        return cached
    settings = spellcheck_settings(cfg)
    strings = list(_as_list(settings["allow_words"]))
    strings.extend(_as_list(settings["allow_stems"]))
    for path in _lexicon_paths(cfg):
        data = _read_json(path)
        if data is not None:
            strings.extend(_iter_strings(data))
    data = _glossary_dict(glossary) if glossary is not None else None
    if data is not None:
        strings.extend(_iter_strings(data))
    words = set()
    for text in strings:
        for token in CYRILLIC_WORD_RE.findall(text):
            token = token.translate(APOSTROPHE_TRANS).casefold()
            if len(token) >= MIN_TOKEN_LETTERS:
                words.add(token)
    stems = {_stem(word) for word in words if len(_stem(word)) >= MIN_STEM_LETTERS}
    for text in _as_list(settings["allow_stems"]):
        for token in CYRILLIC_WORD_RE.findall(text):
            token = token.translate(APOSTROPHE_TRANS).casefold()
            if len(token) >= MIN_TOKEN_LETTERS:
                stems.add(token)
    result = (frozenset(words), frozenset(stems))
    _LEXICON_CACHE[signature] = result
    return result


def _visible_text(text):
    visible = TAG_RE.sub(" ", text or "")
    visible = ESCAPE_RE.sub(" ", visible)
    visible = PLACEHOLDER_RE.sub(" ", visible)
    visible = URL_RE.sub(" ", visible)
    return SOUND_RE.sub(" ", visible)


SENTENCE_BREAKS = ".!?…\n"


def _is_sentence_start(text, index):
    """True when only spaces/quotes/dashes separate the token from a break."""
    prefix = text[:index].rstrip(" \t\"'«»„“”'’()")
    return not prefix or prefix[-1] in SENTENCE_BREAKS


def _visible_tokens(text):
    """Yield (token, sentence_start) pairs of visible UTF-8 Cyrillic words."""
    visible = _visible_text(text)
    for match in TOKEN_RE.finditer(visible):
        yield match.group(0), _is_sentence_start(visible, match.start())


def _raw_lookup(dictionary, word):
    raw = word.translate(APOSTROPHE_TRANS)
    if dictionary.lookup(raw):
        return True
    lower = raw.lower()
    if lower != raw and dictionary.lookup(lower):
        return True
    capital = lower[:1].upper() + lower[1:]
    return capital != raw and bool(dictionary.lookup(capital))


def _lookup_word(dictionary, word):
    key = (id(dictionary), word)
    cached = _LOOKUP_CACHE.get(key)
    if cached is not None:
        return cached
    result = bool(_raw_lookup(dictionary, word))
    _LOOKUP_CACHE[key] = result
    return result


def _token_known(dictionary, token):
    if "-" in token:
        if _lookup_word(dictionary, token):
            return True
        parts = [part for part in token.split("-") if part]
        return bool(parts) and all(_lookup_word(dictionary, part) for part in parts)
    return _lookup_word(dictionary, token)


def _lexicon_match(piece, words, stems):
    if piece in words:
        return True
    return any(piece.startswith(stem) and len(piece) <= len(stem) + MAX_STEM_EXTRA
               for stem in stems)


def _piece_known(piece, dictionary, words, stems):
    return _lexicon_match(piece, words, stems) or _token_known(dictionary, piece)


def unknown_words(uk, cfg, glossary=None):
    """Return unknown Ukrainian words of ``uk`` in order of appearance."""
    settings = spellcheck_settings(cfg)
    if not settings["enabled"]:
        return []
    dictionary = load_dictionary(settings["dict_dir"])
    if dictionary is None:
        return []
    words, stems = allowed_lexicon(cfg, glossary)
    unknown, seen = [], set()
    for token, sentence_start in _visible_tokens(uk):
        raw = token.translate(APOSTROPHE_TRANS)
        if len(raw.replace("-", "")) < MIN_TOKEN_LETTERS:
            continue
        low = raw.casefold()
        if low in seen:
            continue
        seen.add(low)
        if _lexicon_match(low, words, stems):
            continue
        if _token_known(dictionary, token):
            continue
        if "-" in low:
            parts = [part for part in low.split("-") if part]
            if parts and all(_piece_known(part, dictionary, words, stems)
                             for part in parts):
                continue
        if not sentence_start and raw[:1].isupper():
            continue  # proper name inside a sentence (Хазіме, Зайоне, ...)
        unknown.append(token)
    return unknown


def spellcheck_errors(uk, cfg, glossary=None):
    """Gate error strings for unknown words; empty list = accept."""
    words = unknown_words(uk, cfg, glossary)
    if not words:
        return []
    return ["Unknown Ukrainian word(s) %s: not found in the Ukrainian dictionary; "
            "replace them with real Ukrainian words (typical model inventions: "
            "«похуре» -> «похмуре», «потворщину» -> «місиво», "
            "«Принаймні», not «Принайменш»)."
            % ", ".join("«%s»" % word for word in words[:5])]


def unknown_word_details(uk, cfg, glossary=None):
    """QA scanner detail strings (Ukrainian) for the unknown-word finding."""
    words = unknown_words(uk, cfg, glossary)
    if not words:
        return []
    return ["невідоме слово: " + ", ".join(words[:5])]
