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


def _root_path(value):
    """Resolve a CLI path relative to the project root, not the caller cwd."""
    path = Path(value)
    return path if path.is_absolute() else ROOT / path
_JSONL_LOCK = threading.Lock()

SYSTEM_PROMPT = """Ти — редактор українського перекладу візуальної новели. Оціни пари EN→UK.
Поверни компактний JSON лише за наданою схемою: масив "verdicts" — рівно по
одному вердикту на кожен рядок у порядку батчу (без key); категорії, коментар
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
Шкала: ok — зміст точний і українська природна; minor — дрібна стилістична або
лексична неточність без втрати змісту; major — втрата/спотворення змісту,
обрізання, росіянізм, зламаний тег/плейсхолдер або нечитабельність.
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
    """Load the latest valid record per key/text/judge/rubric identity.

    When allowed_models is supplied, records from other models are ignored
    before selecting the latest record, so a pool can reuse any of its entries.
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
                  "verdict", "comment", "suggested_uk")
        if not all(isinstance(row.get(field), str) for field in fields):
            continue
        if not isinstance(row.get("categories"), list) or not all(
                isinstance(value, str) for value in row["categories"]):
            continue
        if allowed is not None and row["model"] not in allowed:
            continue
        identity = (row["key"], row["uk_sha1"], row["judge"],
                    row["rubric_version"])
        cache[identity] = row
    return cache


def cache_identity(row, judge, model, rubric_version):
    """Return the model-independent identity used by the cache lookup."""
    return (row["key"], row["uk_sha1"], judge, rubric_version)


def partition_rows(rows, cache_path, judge, model, rubric_version, force=False, models=None):
    allowed_models = parse_model_list(models) if models is not None else [model]
    allowed = set(allowed_models)
    cache = load_judgements(cache_path, allowed_models=allowed)
    cached, todo = [], []
    for row in rows:
        record = cache.get(cache_identity(row, judge, model, rubric_version))
        if record is not None and record["model"] in allowed and not force:
            cached.append((row, record))
        else:
            todo.append(row)
    return cached, todo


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


def make_record(row, result, judge, model, rubric_version):
    return {
        "key": row["key"], "file": row["file"], "line": row["line"],
        "speaker": row["speaker"], "origin": row["origin"],
        "uk_sha1": row["uk_sha1"], "judge": judge, "model": model,
        "rubric_version": rubric_version, "verdict": result["verdict"],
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
    "THIS REQUEST IS QA EVALUATION, NOT TRANSLATION. Ignore earlier translation "
    "output format; evaluate each provided uk against en with the context above; "
    "return strict JSON per rubric below."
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
    """Judge system prompt: the translator's context, then the QA override.

    Mirrors renpy_tl.llm.ask_llm (system_prompt + glossary/lore context +
    speaker-gender rule + interpolation rules) and appends the judge rubric.
    Returns None when the translator context cannot be assembled, so the
    caller can fall back to the compact legacy prompt.
    """
    try:
        from renpy_tl import llm as L
        file_glossary = glossary_text + "\nCurrent script file: " + str(
            batch[0].get("file", ""))
        parts = [L.system_prompt(cfg),
                 L.glossary_prompt(cfg, file_glossary, payload)]
        if L.speaker_genders(glossary_text):
            parts.append(L.SPEAKER_GENDER_RULE)
        if hasattr(L, "interpolation_rules"):
            rule = L.interpolation_rules(glossary_text, payload)
            if rule:
                parts.append(rule)
    except Exception:
        return None
    return "".join(parts) + "\n\n" + QA_OVERRIDE + "\n\n" + SYSTEM_PROMPT


def response_schema(count):
    """Compact judge schema: a verdicts array (one per batch line) plus
    details only for non-ok rows; keeps completion tokens small."""
    return {
        "type": "object", "required": ["verdicts", "details"],
        "additionalProperties": False,
        "properties": {
            "verdicts": {
                "type": "array",
                "items": {"type": "string", "enum": list(VERDICTS)},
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

    Accepts {"verdicts": [...], "details": [...]}; details are only allowed
    for non-ok verdicts (indexed from 0, unique). ok rows normalize to empty
    categories/comment/suggested_uk.
    """
    if not isinstance(data, dict):
        raise ValueError("відповідь не є об'єктом")
    verdicts = data.get("verdicts")
    if not isinstance(verdicts, list):
        raise ValueError("відповідь не містить список verdicts")
    ids = [str(value) for value in ids]
    if len(verdicts) != len(ids) or len(set(ids)) != len(ids):
        raise ValueError("кількість verdicts не збігається з батчем")
    details = data.get("details")
    if details is None:
        details = []
    if not isinstance(details, list):
        raise ValueError("details має бути списком")
    detail_by_index = {}
    allowed_fields = {"index", "categories", "comment", "suggested_uk"}
    for detail in details:
        if not isinstance(detail, dict) or set(detail) != allowed_fields:
            raise ValueError("невірні поля details")
        index = detail.get("index")
        if (isinstance(index, bool) or not isinstance(index, int)
                or not 0 <= index < len(ids)):
            raise ValueError("index у details поза межами батчу")
        if index in detail_by_index:
            raise ValueError("дубль index у details")
        if verdicts[index] == "ok":
            raise ValueError("details лише для non-ok вердиктів")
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
        verdict = verdicts[position]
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
            raise JudgeError("у cfg.llm немає base_url")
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
                abort=None, abort_reason=None):
    """Retry a whole invalid batch, split it, and log terminal per-key errors.

    Only response-validation failures trigger retries/splitting.  Transport or
    HTTP failures (JudgeError) are terminal for the batch and set ``abort`` so
    the run stops sending further batches to a dead server or exhausted quota.
    """
    if retries < 1:
        raise ValueError("retries має бути не меншим за 1")
    if abort is not None and abort.is_set():
        return {}, []
    last_error = "немає спроб"
    transport_error = False
    for _ in range(retries):
        try:
            data = runner.request(batch)
            return validate_results(data, [row["key"] for row in batch]), []
        except JudgeError as exc:
            last_error = str(exc)
            transport_error = True
            break
        except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
            last_error = str(exc)
    if not transport_error and len(batch) >= 4:
        middle = len(batch) // 2
        left_results, left_failures = judge_batch(
            runner, batch[:middle], 1, errors_path, abort, abort_reason)
        if abort is not None and abort.is_set():
            return left_results, left_failures
        right_results, right_failures = judge_batch(
            runner, batch[middle:], 1, errors_path, abort, abort_reason)
        left_results.update(right_results)
        return left_results, left_failures + right_failures
    for row in batch:
        append_jsonl(errors_path, [{
            "key": row["key"], "file": row["file"], "line": row["line"],
            "error": last_error,
        }])
    if transport_error and abort is not None:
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
    print("Моделі кешу (не оцінюються): %s" %
          (",".join(cached_models) or "(порожньо)"), flush=True)
    print("Всього рядків: %d" % stats["selected"])
    print("З кешу: %d" % stats["cached"])
    print("У черзі: %d" % stats["todo"])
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
        errors_path=DEFAULT_ERRORS, workers=1, models=None, cached_models=None):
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
    cached_model_names = parse_model_list(cached_models) or list(model_names)
    combined_models = list(model_names)
    for name in cached_model_names:
        if name not in combined_models:
            combined_models.append(name)
    rows = collect_rows(cfg, only=only, keys=read_keys_file(keys_file) if keys_file else None)
    cached, todo = partition_rows(
        rows, cache_path, backend, model, rubric_version, force, models=combined_models)
    if limit is not None:
        todo = todo[:limit]
    entries = list(cached)
    judged = 0
    errors = 0
    stats = {
        "backend": backend, "model": model, "models": model_names,
        "cached_models": cached_model_names,
        "selected": len(rows), "cached": len(cached), "todo": len(todo),
        "judged": 0, "errors": 0, "entries": entries,
    }
    api_keys = _read_lines(api_keys_file) if api_keys_file else resolve_api_keys(cfg)
    if not api_keys:
        raise ValueError("файл API-ключів порожній")
    # Each model has an independent rate limiter and API-key rotation counter.
    runners = [JudgeRunner(cfg, backend, name, api_keys=api_keys) for name in model_names]
    first_batch = next(batches_for_rows(todo, batch_size), None)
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
            print("Перші 800 символів system+user:\n" + combined[:800])
        else:
            print("Dry-run: HTTP не виконується; черга порожня")
    else:
        retries = max(1, int(cfg.get("retries", 3)))
        batches = list(batches_for_rows(todo, batch_size))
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
                return batch, [], 0
            results, failures = judge_batch(
                runner, batch, retries, errors_path,
                abort=abort, abort_reason=abort_reason)
            new_records = []
            batch_errors = 0
            for row in batch:
                if row["key"] not in results:
                    batch_errors += 1
                    continue
                record = make_record(
                    row, results[row["key"]], backend, runner.model, rubric_version)
                new_records.append(record)
            if new_records:
                # Worker threads append as soon as their batch is complete.
                append_jsonl(cache_path, new_records)
            return batch, new_records, batch_errors

        if workers == 1:
            outcomes = [process_batch(item) for item in scheduled]
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                # map preserves batch order for deterministic entries/report;
                # cache writes still happen inside each completed worker task.
                outcomes = list(executor.map(process_batch, scheduled))
        for batch, new_records, batch_errors in outcomes:
            errors += batch_errors
            judged += len(new_records)
            records_by_key = {record["key"]: record for record in new_records}
            for row in batch:
                record = records_by_key.get(row["key"])
                if record is not None:
                    entries.append((row, record))
        entries.sort(key=lambda pair: (pair[0]["file"], pair[0]["line"], pair[0]["key"]))
        write_report(out_path, entries)
        stats["aborted"] = abort.is_set()
        stats["abort_reason"] = abort_reason.get("reason", "")
        stats["skipped"] = max(0, len(todo) - judged - errors)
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
        help="кома-розділений список моделей, чиї записи кешу вважаються актуальними")
    parser.add_argument("--only", action="append", help="маска файлів; можна кілька")
    parser.add_argument("--keys", help="лише ці key (один на рядок)")
    parser.add_argument("--limit", type=int, help="максимум рядків у черзі")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--workers", type=int, default=1, help="кількість паралельних батчів; мінімум 1")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    parser.add_argument("--rubric-version", default=DEFAULT_RUBRIC_VERSION)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--api-keys", help="файл API-ключів для ротації")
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
    return run(cfg, backend=args.backend, model=args.model, models=models, only=args.only,
               cached_models=parse_model_list(args.cached_models),
               keys_file=args.keys, limit=args.limit, batch_size=args.batch_size,
               workers=args.workers, cache_path=_root_path(args.cache),
               rubric_version=args.rubric_version,
               force=args.force, dry_run=args.dry_run, out_path=_root_path(args.out),
               api_keys_file=_root_path(args.api_keys) if args.api_keys else None,
               errors_path=DEFAULT_ERRORS)


if __name__ == "__main__":
    main()