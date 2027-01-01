"""LLM judge for semantic QA of generated Ren'Py translations.

Stdlib + pipeline helpers only.  It reads translations, requests structured
verdicts from an OpenAI-compatible backend, and maintains a resumable JSONL
cache and a TSV report without modifying pipeline.py.
"""
import argparse
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request

import pipeline as P


CATEGORIES = (
    "mistranslation", "omission", "addition", "untranslated", "russianism",
    "grammar", "gender", "terminology", "quote_or_tag", "truncation", "style",
)
VERDICTS = ("ok", "minor", "major")
TSV_COLUMNS = (
    "key", "file", "line", "speaker", "origin", "verdict", "model", "categories",
    "comment", "en", "uk", "suggested_uk",
)
ROOT = Path(P.ROOT)
DEFAULT_CACHE = ROOT / "cache" / "qa_judgements.jsonl"
DEFAULT_OUT = ROOT / "logs" / "qa_report.tsv"
DEFAULT_ERRORS = ROOT / "logs" / "qa_judge_errors.jsonl"
DEFAULT_CONTROL_SAMPLE = 20
DEFAULT_SELECT_SEED = 20261231
JUDGE_PROMPT_VERSION = 3  # Bump when judge prompt/payload assembly changes.


def _root_path(value):
    """Resolve a CLI path relative to the project root, not the caller cwd."""
    path = Path(value)
    return path if path.is_absolute() else ROOT / path
_JSONL_LOCK = threading.Lock()

SYSTEM_PROMPT = """Ти — редактор українського перекладу візуальної новели. Оціни пари EN→UK.
Поверни компактний JSON лише за наданою схемою: об'єкт "verdicts" — рівно
одна властивість на кожен рядок батчу, ключі "0".."N-1" (номер рядка у батчі
-> вердикт, без key; усі ключі обов'язкові); категорії, коментар
і suggested_uk — лише в масиві "details" для рядків з оцінкою, відмінною від
ok, де кожен елемент містить "index" (номер рядка у батчі, від 0),
"categories", "comment" і "suggested_uk"; для рядків з оцінкою ok жодних
деталей не потрібно.
Категорії дефектів: mistranslation (зміст не той), omission (пропущено зміст або
речення), addition (додано зайве), untranslated (англійські фрагменти або
залишки), russianism (росіянізми/суржик), grammar (відмінки, узгодження, кальки),
gender (неправильний рід, звертання або {ukg}), terminology (глосарій/імена),
quote_or_tag (зламані лапки, теги або плейсхолдери), truncation (обрізано),
style (неприродність без зміни змісту).
Шкала:
ok — зміст точний, українська граматично правильна й природна; рід мовця/адресата,
  звертання, відмінки, імена та терміни без помилок.
minor — стилістика, лексика, відтінок, граматична помилка (відмінок/узгодження),
  неправильний рід чи звертання, спотворене ім'я/термін глосарію (якщо зрозуміло,
  хто/що), посимвольна транслітерація вигуку або легка неточність без зміни фактів:
  неприродний вислів, калька без спотворення, неточне слово, яке не змінює
  факту дії/особи/предмета, або непослідовний термін, коли зрозуміло, про кого/що
  йдеться.
major — ЛИШЕ: спотворено або втрачено зміст (інша дія/особа/предмет, перевернутий
  сенс), пропущено частину речення, обрізане речення, росіянізм/суржик, неправильний
  рід мовця чи гравця, звертання «ви» до гравця там, де глосарій вимагає «ти»,
  зламаний/незакритий тег або плейсхолдер, неузгодження роду з [persistent.*] чи
  {ukg}, нечитабельне речення.
Правила вибору:
- Речення читається природно і факт дії/особа/предмет ті самі → це НЕ major (ok або minor).
- Сумнівний випадок між minor і major → minor.
- «Можна сказати краще», стилістичні поради, лайка/вульгарність у перекладі — minor або ok.
- Не вимагай дослівності: природний український переказ без зміни змісту — ok.
- Порушення глосарію (термін/ім'я) — major лише якщо через нього втрачено зміст або
  незрозуміло, хто/що це; інакше minor з категориєю terminology.
- Перед вердиктом ok перевір рід мовця/адресата, відмінки й узгодження, звертання
  «ти/ви» за глосарієм, імена персонажів і терміни: будь-яка знайдена помилка —
  minor або major, не ok.
Приклади:
- "Get back up." → "Повертайся назад." — minor (напрямок дії, не major).
- "You pinch her nipple..." → "Ви щипаєте її сосок..." — major (наратор звертається до гравця на «ви» там, де глосарій вимагає «ти»).
- "Be careful what you wish for..." → "Завжди проси про те, чого бажаєш..." — major (перевернуто зміст).
- "Master..." → "Пане..." — minor, якщо з глосарію зрозуміло, що йдеться про того самого «Господаря».
- "It almost looks like she's wetting herself." → "Здається, вона зараз себе обмочить." — ok (природний переказ).
- "You're welcome." → "Нема за що." — ok.
suggested_uk заповнюй лише для major: природний український варіант із
збереженням УСІХ Ren'Py-тегів {...}, інтерполяцій [...], {ukg=...} та лапок;
для інших verdict залишай порожній рядок "".
Контекст є лише для довідки; не повертай його в результаті.
"""


def _read_lines(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError("немає файлу %s" % path)
    return [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def parse_model_list(value):
    """Normalize --models input; an empty value means no pool override."""
    if value is None:
        return []
    values = value.split(",") if isinstance(value, str) else value
    models = []
    for item in values:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if name and name not in models:
            models.append(name)
    return models


def load_glossary(cfg):
    value = cfg.get("glossary", {})
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    path = Path(value)
    if not path.is_file():
        return {}
    try:
        return json.loads(P.read_text(path))
    except (OSError, ValueError):
        return {}


def glossary_excerpt(glossary):
    if not isinstance(glossary, dict):
        return ""
    excerpt = {}
    for name in ("style", "address"):
        if isinstance(glossary.get(name), str):
            excerpt[name] = glossary[name]
    if isinstance(glossary.get("terms"), dict):
        excerpt["terms"] = glossary["terms"].copy()
    characters = {}
    if isinstance(glossary.get("characters"), dict):
        for name, value in glossary["characters"].items():
            if not isinstance(value, dict):
                continue
            slim = {field: value[field] for field in ("uk", "gender")
                    if field in value}
            if slim:
                characters[name] = slim
    if characters:
        excerpt["characters"] = characters
    if not excerpt:
        return ""
    return json.dumps(excerpt, ensure_ascii=False)[:4000]


def build_system_prompt(glossary):
    return SYSTEM_PROMPT + "\nКомпактний витяг глосарію:\n" + glossary_excerpt(glossary)


def _context_row(item):
    current = item.current if item.current and item.current != item.source else ""
    return {"speaker": item.speaker, "en": item.source, "uk": current}


def _context_after_count(cfg):
    value = cfg.get("context_after", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def collect_rows(cfg, only=None, keys=None):
    """Collect filled rows, stable file/line order, and judge context.

    Each row carries up to six previous file items as "context" (speaker/en/uk,
    same shape the translator gets) plus an "after" list with up to
    cfg["context_after"] following items for the look-ahead context.
    """
    manual = P.load_manual(P.manual_cache_path(cfg)) if cfg.get("cache") else {}
    wanted = set(keys) if keys is not None else None
    after_count = _context_after_count(cfg)
    rows = []
    for path, rel in P.tl_files(cfg, only):
        items = P.parse(P.read_text(path), P.get_tl_language(cfg))[1]
        previous = []
        file_rows = []
        for index, item in enumerate(items):
            if item.current not in ("", item.source):
                origin = "manual" if manual.get(item.key) == item.current else "cache"
                file_rows.append({
                    "key": item.key, "file": rel, "line": item.line + 1,
                    "speaker": item.speaker, "origin": origin,
                    "en": item.source, "uk": item.current,
                    "context": [_context_row(old) for old in previous[-6:]],
                    "uk_sha1": hashlib.sha1(item.current.encode("utf-8")).hexdigest(),
                    "_index": index,
                })
            previous.append(item)
        for row in file_rows:
            index = row.pop("_index")
            following = items[index + 1:index + 1 + after_count] if after_count else []
            row["after"] = [_context_row(item) for item in following]
        rows.extend(file_rows)
    if wanted is not None:
        rows = [row for row in rows if row["key"] in wanted]
    rows.sort(key=lambda row: (row["file"], row["line"], row["key"]))
    return rows


def load_judgements(path, allowed_models=None):
    """Load the latest valid record per key/text/rubric/prompt identity.

    Identity is independent of the judge backend and model: a cache filled by
    cloud Gemini stays valid when the local fallback takes over (and vice
    versa). When allowed_models is supplied, records from other models are
    ignored before selecting the latest record. Legacy records without
    prompt_sha are stale and ignored.
    """
    path = Path(path)
    if not path.is_file():
        return {}
    allowed = set(parse_model_list(allowed_models)) if allowed_models is not None else None
    cache = {}
    for raw in path.read_bytes().splitlines():
        try:
            row = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        fields = ("key", "uk_sha1", "judge", "model", "rubric_version",
                  "prompt_sha", "verdict", "comment", "suggested_uk")
        if not all(isinstance(row.get(field), str) for field in fields):
            continue
        if not row["prompt_sha"]:
            continue
        if not isinstance(row.get("categories"), list) or not all(
                isinstance(value, str) for value in row["categories"]):
            continue
        if allowed is not None and row["model"] not in allowed:
            continue
        identity = (row["key"], row["uk_sha1"], row["rubric_version"],
                    row["prompt_sha"])
        cache[identity] = row
    return cache


def cache_identity(row, rubric_version, prompt_sha):
    """Content/prompt identity of a row; backend and model do not matter."""
    return (row["key"], row["uk_sha1"], rubric_version, prompt_sha)


def partition_rows(rows, cache_path, rubric_version, prompt_sha, force=False, models=None,
                   cache=None):
    allowed_models = parse_model_list(models) if models is not None else None
    allowed = set(allowed_models) if allowed_models else None
    if cache is None:
        cache = load_judgements(cache_path, allowed_models=allowed_models or None)
    cached, todo = [], []
    for row in rows:
        record = cache.get(cache_identity(row, rubric_version, prompt_sha))
        if record is not None and (allowed is None or record["model"] in allowed) and not force:
            cached.append((row, record))
        else:
            todo.append(row)
    return cached, todo


def content_identity(row):
    """Identity of a row for skipping repeated (speaker, en, uk) judgments."""
    return (row.get("speaker", ""), row.get("en", ""), row.get("uk", ""))


def select_judging_rows(rows, select_keys, control_sample=0, seed=DEFAULT_SELECT_SEED):
    """Keep finding rows plus a deterministic random control sample.

    When select_keys is None selection is disabled and all rows are returned
    unchanged. Otherwise rows whose key is in select_keys are kept and up to
    control_sample remaining rows are sampled with random.Random(seed),
    preserving the original row order.
    """
    rows = list(rows)
    if select_keys is None:
        return rows, None
    wanted = {str(key) for key in select_keys}
    finding_rows = [row for row in rows if row["key"] in wanted]
    rest = [row for row in rows if row["key"] not in wanted]
    if isinstance(control_sample, bool) or not isinstance(control_sample, int):
        count = 0
    else:
        count = max(0, min(control_sample, len(rest)))
    control = random.Random(seed).sample(rest, count) if count else []
    control_keys = {row["key"] for row in control}
    chosen = [row for row in rows
              if row["key"] in wanted or row["key"] in control_keys]
    summary = {
        "findings": len(finding_rows),
        "control": len(control),
        "eligible": len(chosen),
        "total": len(rows),
    }
    return chosen, summary


def _consecutive_error_limit(cfg):
    value = cfg.get("judge_consecutive_errors", 3)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 3
    return value


def load_finding_keys(cfg, findings_path=None, technical_path=None):
    """Collect row keys from scanner/technical reports for --selective."""
    build = Path(cfg.get("build_dir") or "build")
    if findings_path is None:
        findings_path = build / "qa_findings.jsonl"
    if technical_path is None:
        technical_path = build / "qa" / "technical_report.json"
    keys = set()
    findings_path = Path(findings_path)
    if findings_path.is_file():
        for raw in findings_path.read_bytes().splitlines():
            try:
                item = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"]:
                keys.add(item["key"])
    technical_path = Path(technical_path)
    if technical_path.is_file():
        try:
            report = json.loads(technical_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {}
        issues = report.get("issues") if isinstance(report, dict) else None
        if isinstance(issues, list):
            for item in issues:
                if isinstance(item, dict) and isinstance(item.get("key"), str) and item["key"]:
                    keys.add(item["key"])
    return keys


def append_jsonl(path, records):
    """Append UTF-8 JSONL and fsync it, repairing a missing final newline."""
    path = Path(path)
    # A single lock covers open/append/close so cache and error writers from
    # worker threads cannot interleave their records.
    with _JSONL_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    stream.seek(0, os.SEEK_END)
                    stream.write(b"\n")
            for record in records:
                data = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
                stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())


def make_record(row, result, judge, model, rubric_version, prompt_sha):
    return {
        "key": row["key"], "file": row["file"], "line": row["line"],
        "speaker": row["speaker"], "origin": row["origin"],
        "uk_sha1": row["uk_sha1"], "judge": judge, "model": model,
        "rubric_version": rubric_version, "prompt_sha": prompt_sha,
        "verdict": result["verdict"],
        "categories": result["categories"], "comment": result["comment"],
        "suggested_uk": result["suggested_uk"],
        "ts": datetime.now(timezone.utc).isoformat(),
    }


def batches_for_rows(rows, batch_size):
    """Yield contiguous batches without mixing files (context stays local)."""
    if batch_size < 1:
        raise ValueError("batch_size має бути більшим за 0")
    batch = []
    for row in rows:
        if batch and (len(batch) >= batch_size or row["file"] != batch[0]["file"]):
            yield batch
            batch = []
        batch.append(row)
    if batch:
        yield batch


def make_payload(batch, genders=None):
    """Build the judge payload like the translator payload: context lines,
    per-line gender for known speakers, and context_after look-ahead."""
    first = batch[0]
    lines = []
    for row in batch:
        line = {"id": row["key"], "speaker": row["speaker"],
                "en": row["en"], "uk": row["uk"]}
        if genders:
            gender = genders.get(row["speaker"])
            if gender:
                line["gender"] = gender
        lines.append(line)
    payload = {"context": first.get("context", []), "lines": lines}
    after = batch[-1].get("after") or []
    if after:
        # Look-ahead lines after the batch: reference only, not evaluated.
        payload["context_after"] = after
    return payload


QA_OVERRIDE = (
    "THIS REQUEST IS QA EVALUATION, NOT TRANSLATION. Ignore the translation "
    "output format below; evaluate each provided uk against en with the context "
    "below; return strict JSON per rubric above."
)

DEFAULT_RUBRIC_VERSION = "v2"


def glossary_text_for(cfg, glossary=None):
    """Return the glossary as JSON text; cfg["glossary"] may be Path/str/dict."""
    value = cfg.get("glossary") if glossary is None else glossary
    if isinstance(value, dict):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return "{}"
    if value:
        try:
            return Path(value).read_text(encoding="utf-8")
        except OSError:
            return "{}"
    return "{}"


def build_translator_system(cfg, glossary_text, payload, batch):
    """Judge system prompt with the static prefix first.

    The judge rubric, QA override and the translator's static instructions form
    a stable prefix that a prefix-caching server can reuse across batches.
    Dynamic glossary/lore selection and interpolation rules come after it.
    Mirrors renpy_tl.llm.ask_llm (system_prompt + glossary/lore context +
    speaker-gender rule + interpolation rules). Returns None when the
    translator context cannot be assembled, so the caller can fall back to the
    compact legacy prompt.
    """
    try:
        from renpy_tl import llm as L
        file_glossary = glossary_text + "\nCurrent script file: " + str(
            batch[0].get("file", ""))
        static = [SYSTEM_PROMPT, QA_OVERRIDE, L.system_prompt(cfg)]
        if L.speaker_genders(glossary_text):
            static.append(L.SPEAKER_GENDER_RULE)
        dynamic = [L.glossary_prompt(cfg, file_glossary, payload)]
        if hasattr(L, "interpolation_rules"):
            rule = L.interpolation_rules(glossary_text, payload)
            if rule:
                dynamic.append(rule)
    except Exception:
        return None
    return ("\n\n".join(static) + "\n\n"
            + "\n\n".join(part for part in dynamic if part))


def response_schema(count):
    """Compact judge schema: a verdicts object with exactly one required
    property per batch line ("0".."count-1", so grammatically every verdict
    is present) plus details only for non-ok rows; keeps completion tokens
    small and avoids length-mismatch retries on large batches."""
    return {
        "type": "object", "required": ["verdicts", "details"],
        "additionalProperties": False,
        "properties": {
            "verdicts": {
                "type": "object",
                "required": [str(index) for index in range(count)],
                "additionalProperties": False,
                "properties": {
                    str(index): {"type": "string", "enum": list(VERDICTS)}
                    for index in range(count)
                },
            },
            "details": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["index", "categories", "comment", "suggested_uk"],
                    "additionalProperties": False,
                    "properties": {
                        "index": {"type": "integer"},
                        "categories": {
                            "type": "array", "maxItems": 3,
                            "items": {"type": "string", "enum": list(CATEGORIES)},
                        },
                        "comment": {"type": "string"},
                        "suggested_uk": {"type": "string"},
                    },
                },
            },
        },
    }


def judge_prompt_fingerprint(cfg):
    """Deterministic hash of every config/prompt input the judge sees.

    Covers the judge rubric and QA override, the translator system prompt,
    glossary text (terms/rules/gender map), lore.json, context_after look-ahead,
    selective context version, speaker-gender/interpolation rule text and the
    response schema contract. The backend, model and per-batch lines are
    intentionally excluded: verdicts stay reusable across gemini/local.
    """
    glossary = glossary_text_for(cfg)
    translator_system = ""
    lore_text = ""
    selection_version = None
    gender_rule = ""
    interpolation_sample = ""
    try:
        from renpy_tl import llm as L
        translator_system = L.system_prompt(cfg)
        selection_version = getattr(L, "PROMPT_SELECTION_VERSION", None)
        gender_rule = getattr(L, "SPEAKER_GENDER_RULE", "")
        try:
            lore_text = L.read_lore_text(cfg) or ""
        except Exception:
            lore_text = ""
        try:
            data = json.loads(glossary.split("\nCurrent script file:", 1)[0])
            interp = data.get("interpolations") if isinstance(data, dict) else None
            if isinstance(interp, dict) and interp and hasattr(L, "interpolation_rules"):
                payload = {"lines": [{
                    "id": "0",
                    "en": " ".join("[%s]" % code for code in sorted(interp)),
                }]}
                interpolation_sample = L.interpolation_rules(glossary, payload) or ""
        except Exception:
            interpolation_sample = ""
    except Exception:
        pass
    ingredients = {
        "version": JUDGE_PROMPT_VERSION,
        "system": SYSTEM_PROMPT,
        "qa_override": QA_OVERRIDE,
        "translator_system": translator_system,
        "glossary": glossary,
        "lore": lore_text,
        "context_after": _context_after_count(cfg),
        "prompt_selection": selection_version,
        "speaker_gender_rule": gender_rule,
        "interpolation_rules": interpolation_sample,
        "response_schema": response_schema(2),
    }
    blob = json.dumps(ingredients, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _console_safe(text):
    """Make arbitrary prompt text printable on a narrow console encoding."""
    encoding = getattr(sys.stdout, "encoding", None)
    if not encoding:
        return text
    try:
        return str(text).encode(encoding, "replace").decode(encoding)
    except (LookupError, UnicodeError):
        return text


def extract_response(response):
    """Extract JSON from choices[0].message.content, including thinking fences."""
    if not isinstance(response, dict):
        raise ValueError("відповідь LLM не є об'єктом")
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("у відповіді LLM немає choices")
    message = choices[0].get("message", {})
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ValueError("message.content не є рядком")
    for tag in ("think", "thinking", "reasoning"):
        content = re.sub(r"(?s)<%s>.*?</%s>" % (tag, tag), "", content)
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("у відповіді LLM немає JSON")
    return json.loads(content[start:end + 1])


def parse_compact_results(data, ids):
    """Validate the compact judge answer and return results keyed by row key.

    Accepts {"verdicts": {"0": "...", ...}, "details": [...]}; verdicts is an
    object whose keys must be exactly "0".."count-1" (line number -> verdict).
    Details are only expected for non-ok verdicts (indexed from 0, unique);
    a detail entry whose row verdict is "ok" is tolerated and dropped
    (low-effort models sometimes emit one), everything else still raises.
    ok rows normalize to empty categories/comment/suggested_uk.
    """
    if not isinstance(data, dict):
        raise ValueError("відповідь не є об'єктом")
    verdicts = data.get("verdicts")
    if not isinstance(verdicts, dict):
        raise ValueError("verdicts має бути об'єктом з номерами рядків")
    ids = [str(value) for value in ids]
    if len(set(ids)) != len(ids):
        raise ValueError("дубль key у батчі")
    if set(verdicts) != {str(index) for index in range(len(ids))}:
        raise ValueError("набір ключів verdicts не збігається з батчем")
    details = data.get("details")
    if details is None:
        details = []
    if not isinstance(details, list):
        raise ValueError("details має бути списком")
    detail_by_index = {}
    seen_indexes = set()
    allowed_fields = {"index", "categories", "comment", "suggested_uk"}
    for detail in details:
        if not isinstance(detail, dict) or set(detail) != allowed_fields:
            raise ValueError("невірні поля details")
        index = detail.get("index")
        if (isinstance(index, bool) or not isinstance(index, int)
                or not 0 <= index < len(ids)):
            raise ValueError("index у details поза межами батчу")
        if index in seen_indexes:
            raise ValueError("дубль index у details")
        seen_indexes.add(index)
        if verdicts[str(index)] == "ok":
            # Tolerated: low-effort judge models sometimes attach a detail to
            # an ok row; drop it instead of failing the whole batch.
            continue
        categories = detail.get("categories")
        if (not isinstance(categories, list) or len(categories) > 3
                or not all(isinstance(value, str) and value in CATEGORIES
                           for value in categories)):
            raise ValueError("невірні categories")
        if not all(isinstance(detail.get(field), str)
                   for field in ("comment", "suggested_uk")):
            raise ValueError("comment/suggested_uk мають бути рядками")
        detail_by_index[index] = detail
    validated = {}
    for position, key in enumerate(ids):
        verdict = verdicts[str(position)]
        if verdict not in VERDICTS:
            raise ValueError("невідомий verdict")
        detail = detail_by_index.get(position)
        if detail is None:
            validated[key] = {"key": key, "verdict": verdict, "categories": [],
                              "comment": "", "suggested_uk": ""}
        else:
            validated[key] = {
                "key": key, "verdict": verdict,
                "categories": list(detail["categories"]),
                "comment": detail["comment"],
                "suggested_uk": detail["suggested_uk"],
            }
    return validated


def validate_results(data, ids):
    """Validate the judge answer (compact or legacy full format) and return
    results keyed by row key. Legacy {"results": [...]} stays supported for
    existing caches and callers."""
    if isinstance(data, dict) and "verdicts" in data:
        return parse_compact_results(data, ids)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise ValueError("відповідь не містить список results")
    results = data["results"]
    ids = [str(value) for value in ids]
    if len(results) != len(ids) or len(set(ids)) != len(ids):
        raise ValueError("кількість results не збігається з батчем")
    allowed_fields = {"key", "verdict", "categories", "comment", "suggested_uk"}
    seen = set()
    validated = {}
    for result in results:
        if not isinstance(result, dict) or set(result) != allowed_fields:
            raise ValueError("невірні поля результату")
        key = result.get("key")
        if not isinstance(key, str) or key in seen:
            raise ValueError("дубль або нестроковий key")
        if result.get("verdict") not in VERDICTS:
            raise ValueError("невідомий verdict")
        categories = result.get("categories")
        if (not isinstance(categories, list) or len(categories) > 3
                or not all(isinstance(value, str) and value in CATEGORIES
                           for value in categories)):
            raise ValueError("невірні categories")
        if not all(isinstance(result.get(field), str)
                   for field in ("comment", "suggested_uk")):
            raise ValueError("comment/suggested_uk мають бути рядками")
        seen.add(key)
        validated[key] = result
    if seen != set(ids):
        raise ValueError("набір key не збігається з батчем")
    return validated


class JudgeError(Exception):
    def __init__(self, message, retryable=True):
        super().__init__(message)
        self.retryable = retryable


class CircuitBreaker:
    """Stop the judge stage after N consecutive retryable network failures."""

    def __init__(self, limit=3):
        self.limit = max(1, int(limit))
        self.consecutive = 0
        self._lock = threading.Lock()

    def success(self):
        with self._lock:
            self.consecutive = 0

    def failure(self, terminal=False, reason=""):
        """Record a failed batch; return True when the stage must abort."""
        with self._lock:
            if terminal:
                self.consecutive = self.limit
                return True
            self.consecutive += 1
            return self.consecutive >= self.limit


class JudgeRunner:
    """OpenAI-compatible transport with rate-limit retries and API-key rotation."""

    def __init__(self, cfg, backend, model, api_keys=None, opener=None, glossary=None):
        self.cfg = cfg
        self.backend = backend
        self.model = model
        self.api_keys = list(api_keys or ["none"])
        self.key_index = 0
        self.opener = opener
        self.glossary = load_glossary(cfg) if glossary is None else glossary
        self._glossary_text = glossary_text_for(cfg, glossary)
        raw_glossary = cfg.get("glossary") if glossary is None else glossary
        # A configured-but-missing glossary file means the translator context
        # cannot be rebuilt; keep the legacy compact prompt in that case.
        self._glossary_ok = (isinstance(raw_glossary, dict) or not raw_glossary
                             or Path(raw_glossary).is_file())
        self._genders = None
        # Fallback only: the real system prompt depends on the batch payload
        # (lore/glossary selection), so it is built per batch in body_for_batch.
        self.system = build_system_prompt(self.glossary)
        self._lock = threading.Lock()
        self._last_request = 0.0

    def translator_genders(self):
        """{speaker: "m"|"f"} from the glossary, or {} (lazy, cached)."""
        if self._genders is None:
            try:
                from renpy_tl import llm as L
                self._genders = L.speaker_genders(self._glossary_text)
            except Exception:
                self._genders = {}
        return self._genders

    def system_for_batch(self, batch, payload):
        if not self._glossary_ok:
            return self.system
        system = build_translator_system(self.cfg, self._glossary_text,
                                         payload, batch)
        return system if system is not None else self.system

    def body_for_batch(self, batch):
        payload = make_payload(batch, genders=self.translator_genders())
        llm = self.cfg.get("llm", {})
        body = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": self.system_for_batch(batch, payload)},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        extra = llm.get("extra_body", {})
        if isinstance(extra, dict):
            body.update(extra)
        body["model"] = self.model
        body["temperature"] = 0.0
        judge_effort = llm.get("judge_reasoning_effort")
        if isinstance(judge_effort, str) and judge_effort.strip():
            body["reasoning_effort"] = judge_effort.strip()
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "judge", "strict": True,
                            "schema": response_schema(len(batch))},
        }
        return body

    def _wait_interval(self):
        # Hold the lock while sleeping so min_interval_seconds is global across
        # all worker threads, rather than a per-thread delay.
        with self._lock:
            gap = max(0.0, float(self.cfg.get("llm", {}).get("min_interval_seconds", 0) or 0))
            if gap <= 0:
                return
            delay = gap - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()

    def request(self, batch):
        llm = self.cfg.get("llm", {})
        base_url = llm.get("base_url")
        if not base_url:
            raise JudgeError("у cfg.llm немає base_url", retryable=False)
        body = self.body_for_batch(batch)
        timeout = llm.get("timeout", 600)
        http_attempts = max(1, int(self.cfg.get("retries", 3)))
        rate_retries = max(0, int(llm.get("rate_limit_retries", 8)))
        rate_wait = float(llm.get("rate_limit_wait", 60))
        failed_http = 0
        while True:
            self._wait_interval()
            with self._lock:
                key = self.api_keys[self.key_index % len(self.api_keys)]
            try:
                response = _http_post(base_url.rstrip("/") + "/chat/completions",
                                      body, key, timeout, opener=self.opener)
            except urllib.error.HTTPError as exc:
                try:
                    detail = exc.read().decode("utf-8", "replace")[:4000]
                except Exception:
                    detail = ""
                code = exc.code
                daily_quota = code == 429 and re.search(
                    r"per\s+day|perday|requests\s+per\s+day\s+limit", detail, re.I)
                if daily_quota:
                    raise JudgeError(
                        "HTTP 429 (добова квота): %s" % detail[:300],
                        retryable=False)
                quota = code == 429 or (code in (403, 429) and bool(
                    re.search(r"per\s*day|perday|resource_exhausted|quota", detail, re.I)))
                if quota:
                    if rate_retries <= 0:
                        raise JudgeError("HTTP %s після ротації/квоти: %s" % (code, detail[:300]))
                    rate_retries -= 1
                    retry_after = None
                    headers = getattr(exc, "headers", None)
                    if headers is not None:
                        retry_after = headers.get("Retry-After")
                    try:
                        wait = float(retry_after)
                    except (TypeError, ValueError):
                        wait = rate_wait
                    if len(self.api_keys) > 1:
                        with self._lock:
                            self.key_index = (self.key_index + 1) % len(self.api_keys)
                    print("Ліміт API (429/квота): пауза %ss, наступний ключ/повтор" % wait,
                          flush=True)
                    time.sleep(wait)
                    continue
                if 500 <= code < 600 and failed_http + 1 < http_attempts:
                    failed_http += 1
                    time.sleep(min(2 ** (failed_http - 1), 30))
                    continue
                raise JudgeError("HTTP %s: %s" % (code, detail[:300]))
            except (urllib.error.URLError, OSError, http.client.IncompleteRead) as exc:
                if failed_http + 1 >= http_attempts:
                    raise JudgeError("мережева помилка: %s" % exc)
                failed_http += 1
                time.sleep(min(2 ** (failed_http - 1), 30))
                continue
            return extract_response(response)


def _http_post(url, payload, api_key, timeout, opener=None):
    """Replaceable transport seam; localhost bypasses the system proxy."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
    )
    if opener is None:
        local = re.match(r"https?://(localhost|127\.)", url)
        opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if local else []))
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def judge_batch(runner, batch, retries, errors_path=DEFAULT_ERRORS,
                abort=None, abort_reason=None, breaker=None):
    """Retry a whole invalid batch, split it, and log terminal per-key errors.

    Only response-validation failures trigger retries/splitting.  Transport or
    HTTP failures (JudgeError) never split the batch; a retryable failure is
    counted by the circuit breaker and stops the run after the configured
    number of consecutive failures, while a terminal error (daily quota or a
    missing endpoint) aborts immediately.
    """
    if retries < 1:
        raise ValueError("retries має бути не меншим за 1")
    if abort is not None and abort.is_set():
        return {}, []
    last_error = "немає спроб"
    transport_error = False
    terminal_error = False
    for _ in range(retries):
        try:
            data = runner.request(batch)
        except JudgeError as exc:
            last_error = str(exc)
            transport_error = True
            terminal_error = not getattr(exc, "retryable", True)
            break
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            last_error = str(exc)
            continue
        if breaker is not None:
            breaker.success()
        try:
            return validate_results(data, [row["key"] for row in batch]), []
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            last_error = str(exc)
    if not transport_error and len(batch) >= 4:
        middle = len(batch) // 2
        left_results, left_failures = judge_batch(
            runner, batch[:middle], 1, errors_path, abort, abort_reason, breaker)
        if abort is not None and abort.is_set():
            return left_results, left_failures
        right_results, right_failures = judge_batch(
            runner, batch[middle:], 1, errors_path, abort, abort_reason, breaker)
        left_results.update(right_results)
        return left_results, left_failures + right_failures
    for row in batch:
        append_jsonl(errors_path, [{
            "key": row["key"], "file": row["file"], "line": row["line"],
            "error": last_error,
        }])
    if transport_error:
        if breaker is None:
            should_abort = True
        else:
            should_abort = breaker.failure(terminal=terminal_error,
                                           reason=last_error)
        if should_abort and abort is not None:
            if abort_reason is not None:
                abort_reason["reason"] = last_error
            abort.set()
    return {}, [(row, last_error) for row in batch]


def write_report(path, entries):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(TSV_COLUMNS), delimiter="\t",
                            lineterminator="\n")
    writer.writeheader()
    for row, record in sorted(entries, key=lambda pair: (
            pair[0]["file"], pair[0]["line"], pair[0]["key"])):
        writer.writerow({
            "key": row["key"], "file": row["file"], "line": row["line"],
            "speaker": row["speaker"], "origin": row["origin"],
            "verdict": record["verdict"], "model": record["model"],
            "categories": ",".join(record["categories"]),
            "comment": record["comment"], "en": row["en"], "uk": row["uk"],
            "suggested_uk": record["suggested_uk"],
        })
    P.write_atomic(Path(path), output.getvalue())


def print_report(stats, out_path, dry_run):
    models = stats.get("models") or [stats["model"]]
    print("QA-суддя: backend=%s, models=%s, dry-run=%s" %
          (stats["backend"], ",".join(models), dry_run), flush=True)
    cached_models = stats.get("cached_models") or []
    if cached_models:
        print("Моделі кешу (обмежено): %s" % ",".join(cached_models), flush=True)
    else:
        print("Моделі кешу: усі (кеш не залежить від backend/моделі)", flush=True)
    print("Всього рядків: %d" % stats["selected"])
    if stats.get("selective"):
        sel = stats["selective"]
        print("Вибірково: знахідки %d, контроль %d, усього %d" %
              (sel.get("findings", 0), sel.get("control", 0), sel.get("total", 0)))
    print("З кешу: %d" % stats["cached"])
    print("У черзі: %d" % stats["todo"])
    if stats.get("reused"):
        print("Повторів із кешу (без LLM): %d" % stats["reused"])
    if stats.get("deduplicated"):
        print("Повторів без LLM (однакові speaker+en+uk): %d" % stats["deduplicated"])
    print("Оцінено за прогін: %d" % stats["judged"])
    print("Помилок: %d" % stats["errors"])
    if stats.get("aborted"):
        print("ПЕРЕРВАНО: %s" % (stats.get("abort_reason") or "помилка судді"))
    if stats.get("skipped"):
        print("Не надіслано (пропущено): %d" % stats["skipped"])
    verdicts = Counter(entry[1]["verdict"] for entry in stats["entries"])
    categories = Counter(category for _, record in stats["entries"]
                         for category in record["categories"])
    print("Розподіл verdict:")
    for verdict in VERDICTS:
        print("  %s | %d" % (verdict, verdicts.get(verdict, 0)))
    print("Топ категорій:")
    for category, count in sorted(categories.items(), key=lambda item: (-item[1], item[0]))[:10]:
        print("  %s | %d" % (category, count))
    if not categories:
        print("  (немає)")
    print("Звіт: %s%s" % (out_path, " (dry-run, файл не створюється)" if dry_run else ""))


def run(cfg, backend="gemini", model=None, only=None, keys_file=None,
        limit=None, batch_size=10, cache_path=DEFAULT_CACHE,
        rubric_version=DEFAULT_RUBRIC_VERSION,
        force=False, dry_run=False, out_path=DEFAULT_OUT, api_keys_file=None,
        errors_path=DEFAULT_ERRORS, workers=1, models=None, cached_models=None,
        select_keys=None, control_sample=0, seed=DEFAULT_SELECT_SEED):
    """Run selection/cache/report logic; dry-run performs no transport calls."""
    if workers < 1:
        raise ValueError("workers має бути більшим за 0")
    requested_models = parse_model_list(models)
    if model is not None and requested_models:
        raise ValueError("--model і --models взаємовиключні")
    if backend == "local" and len(requested_models) > 1:
        raise ValueError("для backend local допускається лише одна модель")
    model_names = requested_models or [model or cfg.get("llm", {}).get("model")]
    if not model_names or not all(isinstance(name, str) and name for name in model_names):
        raise ValueError("не вказано модель")
    model = model_names[0]
    cached_model_names = parse_model_list(cached_models)
    combined_models = list(model_names)
    for name in cached_model_names:
        if name not in combined_models:
            combined_models.append(name)
    # Model filtering is opt-in via --cached-models; by default any model's
    # record is valid because the cache is keyed by prompt/content identity.
    allowed_models = combined_models if cached_model_names else None
    prompt_sha = judge_prompt_fingerprint(cfg)
    rows = collect_rows(cfg, only=only, keys=read_keys_file(keys_file) if keys_file else None)
    eligible_rows, selective_summary = select_judging_rows(
        rows, select_keys, control_sample, seed)
    cache_map = load_judgements(cache_path, allowed_models=allowed_models)
    cached, todo = partition_rows(
        eligible_rows, cache_path, rubric_version, prompt_sha, force,
        models=allowed_models, cache=cache_map)
    if limit is not None:
        todo = todo[:limit]
    # Reuse verdicts of identical (speaker, en, uk) rows already in the cache
    # under another key, even when their surrounding context differs.
    content_cache = {}
    if not force:
        allowed_models_set = set(allowed_models) if allowed_models else None
        for row in eligible_rows:
            record = cache_map.get(cache_identity(row, rubric_version, prompt_sha))
            if record is None or (allowed_models_set is not None
                                  and record["model"] not in allowed_models_set):
                continue
            content_cache.setdefault(content_identity(row), record)
    groups = {}
    representatives = []
    reused_entries = []
    for row in todo:
        ident = content_identity(row)
        record = content_cache.get(ident)
        if record is not None:
            result = {field: record[field]
                      for field in ("verdict", "categories", "comment", "suggested_uk")}
            reused_entries.append((row, make_record(
                row, result, record["judge"], record["model"],
                record["rubric_version"], record.get("prompt_sha", prompt_sha))))
            continue
        if ident in groups:
            groups[ident].append(row)
        else:
            groups[ident] = [row]
            representatives.append(row)
    deduplicated = sum(len(members) - 1 for members in groups.values())
    entries = list(cached) + reused_entries
    judged = 0
    errors = 0
    stats = {
        "backend": backend, "model": model, "models": model_names,
        "cached_models": cached_model_names, "prompt_sha": prompt_sha,
        "selected": len(rows), "eligible": len(eligible_rows),
        "cached": len(cached), "todo": len(todo),
        "judged": 0, "errors": 0, "entries": entries,
        "reused": len(reused_entries), "deduplicated": deduplicated,
        "llm_rows": len(representatives),
    }
    if selective_summary is not None:
        stats["selective"] = selective_summary
    api_keys = _read_lines(api_keys_file) if api_keys_file else resolve_api_keys(cfg)
    if not api_keys:
        raise ValueError("файл API-ключів порожній")
    # Each model has an independent rate limiter and API-key rotation counter.
    runners = [JudgeRunner(cfg, backend, name, api_keys=api_keys) for name in model_names]
    first_batch = next(batches_for_rows(representatives, batch_size), None)
    if dry_run:
        if first_batch is not None:
            body = runners[0].body_for_batch(first_batch)
            system = body["messages"][0]["content"]
            user = body["messages"][1]["content"]
            combined = system + "\n" + user
            stats.update({
                "prompt_system_chars": len(system), "prompt_user_chars": len(user),
                "prompt_total_chars": len(combined), "prompt_preview": combined[:800],
            })
            print("Dry-run: HTTP не виконується")
            print("Довжина першого system+user: %d символів (system=%d, user=%d)" %
                  (len(combined), len(system), len(user)))
            print("Перші 800 символів system+user:\n" + _console_safe(combined[:800]))
        else:
            print("Dry-run: HTTP не виконується; черга порожня")
    else:
        retries = max(1, int(cfg.get("retries", 3)))
        breaker = CircuitBreaker(_consecutive_error_limit(cfg))
        batches = list(batches_for_rows(representatives, batch_size))
        # Assign runners before scheduling so workers=1 and workers>1 both
        # use the same deterministic round-robin order.
        scheduled = [
            (batch, runners[index % len(runners)])
            for index, batch in enumerate(batches)
        ]

        abort = threading.Event()
        abort_reason = {}

        def process_batch(item):
            batch, runner = item
            if abort.is_set():
                return [], [], 0
            results, failures = judge_batch(
                runner, batch, retries, errors_path,
                abort=abort, abort_reason=abort_reason, breaker=breaker)
            failure_map = {row["key"]: error for row, error in failures}
            new_records = []
            batch_rows = []
            batch_errors = 0
            for rep in batch:
                members = groups.get(content_identity(rep), [rep])
                batch_rows.extend(members)
                result = results.get(rep["key"])
                if result is None:
                    batch_errors += len(members)
                    error = failure_map.get(rep["key"], "немає результату")
                    extra = [{"key": member["key"], "file": member["file"],
                              "line": member["line"], "error": error}
                             for member in members if member["key"] != rep["key"]]
                    if extra:
                        append_jsonl(errors_path, extra)
                    continue
                for member in members:
                    new_records.append(make_record(
                        member, result, backend, runner.model, rubric_version,
                        prompt_sha))
            if new_records:
                # Worker threads append as soon as their batch is complete.
                append_jsonl(cache_path, new_records)
            return batch_rows, new_records, batch_errors

        if workers == 1:
            outcomes = [process_batch(item) for item in scheduled]
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                # map preserves batch order for deterministic entries/report;
                # cache writes still happen inside each completed worker task.
                outcomes = list(executor.map(process_batch, scheduled))
        for batch_rows, new_records, batch_errors in outcomes:
            errors += batch_errors
            judged += len(new_records)
            records_by_key = {record["key"]: record for record in new_records}
            for row in batch_rows:
                record = records_by_key.get(row["key"])
                if record is not None:
                    entries.append((row, record))
        entries.sort(key=lambda pair: (pair[0]["file"], pair[0]["line"], pair[0]["key"]))
        write_report(out_path, entries)
        stats["aborted"] = abort.is_set()
        stats["abort_reason"] = abort_reason.get("reason", "")
        stats["skipped"] = max(0, len(todo) - judged - errors - len(reused_entries))
    stats["judged"] = judged
    stats["errors"] = errors
    print_report(stats, out_path, dry_run)
    return stats


def resolve_api_keys(cfg):
    """Resolve API keys from config, falling back to llm.api_key_env."""
    llm = cfg.get("llm", {})
    if not isinstance(llm, dict):
        llm = {}
    key = llm.get("api_key") or cfg.get("api_key")
    if key:
        return [str(key)]
    env_name = llm.get("api_key_env")
    if env_name:
        key = os.environ.get(str(env_name), "").strip()
        if not key:
            raise ValueError("немає API-ключа у змінній середовища %s" % env_name)
        return [key]
    return ["none"]


def read_keys_file(path):
    return _read_lines(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--backend", choices=("gemini", "local"), default="gemini")
    parser.add_argument("--config", help="шлях до конфігурації")
    parser.add_argument("--profile", help="назва профілю")
    model_group = parser.add_mutually_exclusive_group()
    model_group.add_argument("--model", help="переозначити cfg.llm.model")
    model_group.add_argument("--models", help="кома-розділений список моделей")
    parser.add_argument(
        "--cached-models",
        help="звузити кеш до вказаних моделей (типово будь-які моделі: кеш "
             "ключується промптом/текстом, не backend чи моделлю)")
    parser.add_argument("--only", action="append", help="маска файлів; можна кілька")
    parser.add_argument("--keys", help="лише ці key (один на рядок)")
    parser.add_argument("--limit", type=int, help="максимум рядків у черзі")
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--workers", type=int, default=1, help="кількість паралельних батчів; мінімум 1")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    parser.add_argument("--rubric-version", default=DEFAULT_RUBRIC_VERSION)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--api-keys", help="файл API-ключів для ротації")
    parser.add_argument("--selective", action="store_true",
                        help="судити лише рядки зі знахідками сканерів + контрольну вибірку")
    parser.add_argument("--control-sample", type=int, default=DEFAULT_CONTROL_SAMPLE,
                        help="розмір випадкової контрольної вибірки для --selective")
    parser.add_argument("--findings",
                        help="JSONL знахідок сканера для --selective (типово build/qa_findings.jsonl)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SELECT_SEED,
                        help="seed контрольної вибірки для --selective")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit не може бути від'ємним")
    if args.batch_size < 1:
        parser.error("--batch-size має бути більшим за 0")
    if args.workers < 1:
        parser.error("--workers має бути більшим за 0")
    if args.control_sample < 0:
        parser.error("--control-sample не може бути від'ємним")
    models = parse_model_list(args.models)
    if args.backend == "local" and len(models) > 1:
        parser.error("--models для backend local допускає лише одну модель")
    config_path = P.find_profile_config(args.profile) if args.profile else args.config
    if not config_path:
        if args.backend == "gemini":
            config_path = P.ROOT / ".config-gemini-pool.json"
        else:
            parser.error("local backend requires --profile or --config")
    cfg = P.load_config(config_path)
    select_keys = None
    if args.selective:
        select_keys = load_finding_keys(cfg, args.findings)
    return run(cfg, backend=args.backend, model=args.model, models=models, only=args.only,
               cached_models=parse_model_list(args.cached_models),
               keys_file=args.keys, limit=args.limit, batch_size=args.batch_size,
               workers=args.workers, cache_path=_root_path(args.cache),
               rubric_version=args.rubric_version,
               force=args.force, dry_run=args.dry_run, out_path=_root_path(args.out),
               api_keys_file=_root_path(args.api_keys) if args.api_keys else None,
               errors_path=DEFAULT_ERRORS,
               select_keys=select_keys, control_sample=args.control_sample,
               seed=args.seed)


if __name__ == "__main__":
    main()