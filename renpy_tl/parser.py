"""Ren'Py translation parser, token protection, and sanitizer."""
import hashlib
import json
import re
from pathlib import Path

from .common import LANG, die, get_tl_language

# ---------- 3. parser and sanitizer ----------
LITERAL = re.compile(r'"((?:\\.|[^"\\])*)"')
# What may stand between the quotes of a one-line Ren'Py string.
LITERAL_BODY = re.compile(r'(?:\\.|[^"\\\r\n])*')
SKIP_STATEMENTS = ("voice", "play", "stop", "queue", "scene", "show", "hide",
                   "with", "$", "pause", "nvl", "window", "#")
GENERATED = {"fonts.rpy", "init_lang.rpy"}


def get_generated_files(cfg):
    """Return generated/extras files for the configured translation language."""
    cfg = cfg or {}
    lang = get_tl_language(cfg)
    generated = set(GENERATED)
    if gender_enabled(cfg):
        generated.add("%s_gender.rpy" % lang[:2])
    extra = cfg.get("extra_rpy")
    if extra is None:
        extra = []
        workspace = cfg.get("workspace")
        if workspace:
            terms = Path(workspace) / "game" / "tl" / lang / "uk_terms.rpy"
            if terms.exists():
                extra = ["uk_terms.rpy"]
    generated.update(extra)
    return generated
GTAG = re.compile(r'\{ukg=[^{}\[\]\\"|]*\|[^{}\[\]\\"|]*\|[^{}\[\]\\"|]*\}')

UKG_PLACEHOLDER_FORMS = {
    "masculine", "feminine", "neutral", "male", "female", "m", "f", "n",
    "чоловіча", "чоловічий", "жіноча", "жіночий", "нейтральна", "нейтральний",
}
UKG_SHORT_FORMS = {"їв"}


def ukg_errors(text):
    """Return malformed {ukg=...} tags: need three real Ukrainian word forms."""
    errors = []
    for match in re.finditer(r"\{ukg=([^{}]*)\}", text):
        parts = [part.strip() for part in match.group(1).split("|")]
        if len(parts) != 3 or any(not part for part in parts):
            errors.append(match.group(0))
            continue
        if any(re.search(r"[A-Za-z()/]", part) for part in parts):
            errors.append(match.group(0))
            continue
        if any(part.lower() in UKG_PLACEHOLDER_FORMS for part in parts):
            errors.append(match.group(0))
            continue
        if any(len(part) < 3 and part.lower() not in UKG_SHORT_FORMS for part in parts):
            errors.append(match.group(0))
    return errors


def ukg_reflex_errors(text):
    """Return {ukg=...} tags whose three forms mix reflexive and plain verbs."""
    errors = []
    for match in re.finditer(r"\{ukg=([^{}]*)\}", text):
        parts = [part.strip() for part in match.group(1).split("|")]
        if len(parts) != 3 or any(not part for part in parts):
            continue
        reflexive = [part.lower().endswith(("ся", "сь")) for part in parts]
        if any(reflexive) and not all(reflexive):
            errors.append(match.group(0))
    return errors


def pipe_outside_ukg(text):
    """Return pipe-separated Ukrainian runs found outside Ren'Py tags."""
    plain = re.sub(r"\{[^{}]*\}", " ", text)
    pattern = r"[А-Яа-яЇїІіЄєҐґ'’]+(?:\|[А-Яа-яЇїІіЄєҐґ'’]+)+"
    return re.findall(pattern, plain)


def collapse_ukg(text):
    """Replace a valid {ukg=X|X|X} tag with its single visible form."""
    def replace(match):
        forms = [part.strip() for part in match.group(1).split("|")]
        if len(forms) == 3 and forms[0] and forms[0] == forms[1] == forms[2]:
            return forms[0]
        return match.group(0)
    return re.sub(r"\{ukg=([^{}]*)\}", replace, text)


GENDER_RPY_TEMPLATE = """init python:
    def _uk_gender_tag(tag, argument):
        forms = [part.strip() for part in argument.split("|")]
        index = %s.get(getattr(store, %s), 2)
        if index >= len(forms):
            index = len(forms) - 1
        value = forms[index] if index >= 0 else ""
        if not value:
            value = next((part for part in reversed(forms) if part), "")
        return [(renpy.TEXT_TEXT, value)]

    config.self_closing_custom_text_tags["ukg"] = _uk_gender_tag
"""


def gender_options(cfg):
    options = cfg.get("gender", {}) if cfg is not None else {}
    if not isinstance(options, dict):
        die("gender має бути об'єктом у конфігурації")
    enabled = options.get("enabled", True)
    if not isinstance(enabled, bool):
        die("gender.enabled має бути true або false")
    variable = options.get("pronoun_variable", "pronoun")
    if not isinstance(variable, str) or not variable.isidentifier():
        die("gender.pronoun_variable має бути назвою змінної Ren'Py")
    masculine = options.get("masculine_values", ["he/him"])
    feminine = options.get("feminine_values", ["she/her"])
    for key, values in (("masculine_values", masculine), ("feminine_values", feminine)):
        if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
            die("gender.%s має бути списком непорожніх рядків" % key)
    if set(masculine).intersection(feminine):
        die("gender.masculine_values і gender.feminine_values не можуть перетинатися")
    return enabled, variable, masculine, feminine


def gender_enabled(cfg):
    return gender_options(cfg)[0]


def gender_rpy(cfg):
    enabled, variable, masculine, feminine = gender_options(cfg)
    if not enabled:
        return None
    pronoun_indexes = {value: 0 for value in masculine}
    pronoun_indexes.update({value: 1 for value in feminine})
    return GENDER_RPY_TEMPLATE % (
        json.dumps(pronoun_indexes, ensure_ascii=True),
        json.dumps(variable, ensure_ascii=True),
    )


def replaceable_tokens(cfg):
    values = cfg.get("replaceable", []) if cfg is not None else []
    if (not isinstance(values, list)
            or not all(isinstance(value, str) and value for value in values)):
        die("replaceable має бути списком непорожніх рядків")
    return set(values)


def replaceable(token, cfg=None):
    return (token[:1] == "[" and token[1:-1].split("!")[0]
            in replaceable_tokens(cfg))


def _all_expression_literals(token):
    """Return every quoted literal in one interpolation, including empty ones.

    Positions refer to the literal content, not to its quotes.  The scanner
    deliberately does not try to parse Python: it only has to find string
    delimiters while respecting backslash escapes and nested square brackets.
    """
    if (not isinstance(token, str) or len(token) < 2
            or not token.startswith("[") or token.startswith("[[")
            or not token.endswith("]")):
        return []
    literals = []
    i, end = 1, len(token) - 1
    while i < end:
        char = token[i]
        if char not in ("'", '"'):
            i += 1
            continue
        quote = char
        start = i + 1
        j = start
        while j < end:
            if token[j] == "\\":
                j += 2
                continue
            if token[j] == quote:
                break
            j += 1
        if j < end:
            literals.append((start, j, quote, token[start:j]))
            i = j + 1
        else:
            i += 1
    return literals


def _expression_skeleton(token):
    """Return token with all literal contents removed, retaining its code."""
    literals = _all_expression_literals(token)
    if not literals:
        return token
    chunks, cursor = [], 0
    for start, end, _quote, _content in literals:
        chunks.append(token[cursor:start])
        chunks.append(token[end:end + 1])  # closing quote
        cursor = end + 1
    chunks.append(token[cursor:])
    return "".join(chunks)


def expression_literals(token):
    """Return translatable Python string literals inside an interpolation.

    Each result is ``(start, end, quote, content)``; start/end delimit the
    content and therefore exclude the original quote.  Empty literals and
    literals containing no letters are runtime/code values, not text to send
    to the translator.  Ren'Py's ``[[`` escape is not an interpolation.
    """
    result = []
    for start, end, quote, content in _all_expression_literals(token):
        if content and re.search(r"[^\W\d_]", content):
            result.append((start, end, quote, content))
    return result


def replace_expression_literals(token, mapping):
    """Replace literal contents without changing quotes or expression code.

    A translated quote which would make the expression parse differently is
    rejected by comparing the skeletons before and after replacement.
    """
    literals = _all_expression_literals(token)
    if not literals:
        return token
    chunks, cursor = [], 0
    for start, end, _quote, content in literals:
        replacement = mapping.get(content, content)
        if not isinstance(replacement, str):
            raise ValueError("переклад літерала має бути рядком")
        replacement = replacement.replace("\\", "\\\\")
        replacement = replacement.replace(_quote, "\\" + _quote)
        replacement = replacement.replace("\n", "\\n").replace("\r", "\\r")
        chunks.append(token[cursor:start])
        chunks.append(replacement)
        chunks.append(token[end:end + 1])
        cursor = end + 1
    chunks.append(token[cursor:])
    replaced = "".join(chunks)
    if _expression_skeleton(token) != _expression_skeleton(replaced):
        raise ValueError("скелет виразу після перекладу літералів змінено")
    return replaced


def normalize_token(t):
    if t.startswith("[") and t.endswith("]") and not t.startswith("[["):
        inner = t[1:-1]
        if "'" in inner or '"' in inner:
            # Literal contents are translated; the expression around them is
            # still part of the runtime value and must remain unchanged.
            return _expression_skeleton(t)
        inner = inner.split("!", 1)[0]
        inner = inner.split(":", 1)[0]
        return "[" + inner + "]"
    return t


def what_span(code):
    """Span of the spoken text: last string literal outside parentheses."""
    words = code.split(None, 1)
    if not words or words[0] in SKIP_STATEMENTS:
        return None
    depth, i, found = 0, 0, None
    while i < len(code):
        c = code[i]
        if c == '"':
            m = LITERAL.match(code, i)
            if not m:
                return None
            if depth == 0:
                found = m.span(1)
            i = m.end()
            continue
        if c == "#":
            break
        depth += c in "(["
        depth -= c in ")]"
        i += 1
    return found


class Item:
    def __init__(self, key, source, speaker, line, span, current):
        self.key, self.source, self.speaker = key, source, speaker
        self.line, self.span, self.current = line, span, current

    @property
    def done(self):
        return self.current not in ("", self.source)


def make_key(block, n, source):
    return "%s:%s:%s" % (block, n, hashlib.sha1(source.encode("utf-8")).hexdigest()[:12])


def parse(text, lang=None):
    explicit_lang = lang is not None
    lang = lang or LANG
    lines = text.splitlines(True)
    items, block, comments, count, old = [], None, [], 0, None
    for no, line in enumerate(lines):
        stripped = line.strip()
        if explicit_lang:
            head = re.match(
                r"^\s*translate\s+%s\s+(\w+)(?:\s+[^:]*)?:" % re.escape(lang),
                line,
            )
            if head:
                block, comments, count, old = head.group(1), [], 0, None
                continue
        else:
            head = re.match(
                r"^\s*translate\s+(\w+)\s+(\w+)(?:\s+[^:]*)?:", line
            )
            if head:
                lang, block = head.groups()
                comments, count, old = [], 0, None
                continue
        if block is None or not stripped or block in ("python", "style"):
            continue
        if block == "strings":
            if stripped.startswith(("old ", "new ")):
                m = LITERAL.search(line)
                if not m:
                    continue
                if stripped.startswith("old "):
                    old = m.group(1)
                elif old is not None:
                    items.append(Item(make_key("strings", 0, old), old, "UI",
                                      no, m.span(1), m.group(1)))
                    old = None
        elif stripped.startswith("#"):
            code = stripped[1:].strip()
            span = what_span(code)
            if span and line[:1] in " \t":
                comments.append((code[:code.rfind('"', 0, span[0])].strip(),
                                 code[span[0]:span[1]]))
        else:
            span = what_span(line)
            if span and count < len(comments):
                speaker, source = comments[count]
                items.append(Item(make_key(block, count, source), source,
                                  speaker or "narrator", no, span, line[span[0]:span[1]]))
                count += 1
    return lines, items


def malformed_lines(text, lang=None):
    """Return (1-based line number, message) for broken Ren'Py string lines."""
    explicit_lang = lang is not None
    lang = lang or LANG
    errors = []
    block = None
    old_new = re.compile(r'^\s*(old|new)\s+"((?:\\.|[^"\\])*)"\s*(?:#.*)?$')
    service = set(SKIP_STATEMENTS) | {
        "return", "jump", "call", "menu", "if", "elif", "else", "while",
        "for", "pass", "label", "define", "default", "init", "python",
        "screen", "transform", "style", "image", "translate",
    }
    old_new_start = re.compile(r'^(?:old|new)(?:\s|"|$)')
    for no, line in enumerate(text.splitlines()):
        stripped = line.strip()
        head = re.match(r"^\s*translate\s+(\w+)\s+(\w+)(?:\s+[^:]*)?:", line)
        if head:
            header_lang, block_name = head.groups()
            if explicit_lang and header_lang != lang:
                block = None
                continue
            lang, block = header_lang, block_name
            continue
        if block is None or not stripped or block in ("python", "style"):
            continue
        if stripped.startswith("#"):
            continue
        if block == "strings":
            if old_new_start.match(stripped) and not old_new.fullmatch(line):
                errors.append((no + 1, "зламаний рядок old/new: лапки, \\ у кінці або зайвий текст"))
            continue
        first = stripped.split(None, 1)[0]
        if first in service or stripped.startswith("$"):
            continue
        if old_new_start.match(stripped):
            continue
        if '"' not in line:
            continue
        q = line.find('"')
        m = LITERAL.match(line, q)
        if not m:
            errors.append((no + 1, "незакритий рядок (немає закривних лапок)"))
            continue
        # A quoted character name is followed by the actual say literal:
        # "Cove" "" with vpunch is valid Ren'Py syntax.
        if not line[:q].strip() and line[m.end():].lstrip().startswith('"'):
            q2 = line.find('"', m.end())
            m2 = LITERAL.match(line, q2)
            if not m2:
                errors.append((no + 1, "незакритий рядок (немає закривних лапок)"))
                continue
            m = m2
        rest = line[m.end():].strip()
        if rest and not rest.startswith("#"):
            # Ren'Py 8.x allows the "(multiple=N)" suffix after the say
            # literal, optionally followed by "with <transition>".
            suffix = re.match(r"^\(\s*multiple\s*=\s*\d+\s*\)\s*", rest)
            if suffix:
                rest = rest[suffix.end():]
        if rest and not rest.startswith("#") and not re.match(r"^with\s+\S", rest):
            errors.append((no + 1, "зайвий текст після лапок: %s" % line[m.end():].strip()))
    return sorted(errors)


NOT_TRANSLATABLE = {
    "Enter", "Escape", "Ctrl", "Tab", "Page Up", "Page Down", "Start, Guide",
    "DejaVu Sans", "Opendyslexic", "%b %d, %H:%M",
    "DLC{font=DejaVuSans.ttf}★",
}


def translatable(source):
    if source in NOT_TRANSLATABLE:
        return False
    plain = re.sub(r"\{[^{}]*\}|\[(?:[^\[\]]|\[[^\[\]]*\])*\]|\\.", "", source).strip()
    if not re.search(r"[^\W\d_]", plain):
        return False
    if re.fullmatch(r"\S+\.(png|jpe?g|webp|webm|ogg|opus|mp3|wav|ttf|otf|rpy)", plain, re.I):
        return False
    return not re.fullmatch(r"[A-Za-z0-9]+(_[A-Za-z0-9]+)+", plain)


TOKEN = re.compile(
    r"\{\{|\[\["                                   # literal braces
    r"|\{[^{}]*\}"                                  # text tags
    r"|\[(?:[^\[\]]|\[[^\[\]]*\])*\]"               # interpolation
    r"|[\]}]"                                       # unmatched literal closers
    r"|\\[^\"']"                                    # \n \\ \% \{ etc.
    r"|%\([^)]*\)[-#0 +]*[\d.]*[a-zA-Z]|%[sd]|%[aAbB]")  # printf and strftime


def protect(source):
    tokens = []

    def sub(m):
        t = m.group(0)
        kind = "VAR" if t[0] == "[" and t != "[[" else "TAG"
        tokens.append(("[[%s_%d]]" % (kind, len(tokens)), t))
        return tokens[-1][0]
    masked = TOKEN.sub(sub, source)
    return masked.replace('\\"', '"').replace("\\'", "'"), tokens


def tags_nest(text):
    stack = []
    for tag in re.findall(r"(?<!\{)\{(/?[a-z_]+)(?:=[^{}]*)?\}", text):
        if tag.startswith("/"):
            if not stack or stack.pop() != tag[1:]:
                return False
        elif tag in ("b", "i", "u", "s", "plain", "color", "size", "font", "a", "cps", "alpha", "outlinecolor", "k", "rt", "rb"):
            stack.append(tag)
    return True


GENDER_WORD = re.compile(r"^[а-яіїєґ'’]+(?:в|вся|ла|лася|ли|лися)$", re.IGNORECASE)
GENDER_WORDS = {"міг","могла","ліг","лягла","ніс","несла","вів","вела","ріс","росла","сів","сіла","радий","рада","готовий","готова","змушений","змушена","впевнений","впевнена","сам","сама","один","одна","винен","винна","правий","права","живий","жива"}
# Participial adjectives such as «втомлена» do not have a past-tense ending.
GENDER_ADJECTIVE = re.compile(
    r"^[а-яіїєґ'’]+л(?:ено|ена|еного|еному|еним|ений|еній|еною|енім|ених|ий)$",
    re.IGNORECASE,
)
GENDER_STOP = {"він","вона","воно","вони","я","ми","ви","це"}
GENDER_SKIP = {
    # adverbs, conjunctions and common nouns that only look like past-tense verbs
    "знов", "коли", "ніколи", "інколи", "деколи", "відколи", "доколи",
    "крила", "весла", "школи", "села", "сила", "сили", "кров", "любов",
    # Nouns which happen to have a gender-looking suffix.
    "правила", "тепла", "горла", "тепло",
}

# Words which may occur between the player pronoun and its verb.  Keeping
# these separate from the clause boundary words lets «Ти знаєш, коли прийшов»
# be checked without treating every later gender-looking noun as the player.
GENDER_FILL = GENDER_SKIP | {
    "не", "вже", "так", "дуже", "давно", "тут", "мабуть", "й", "б", "ще",
    "навіть", "просто", "тільки", "навколо", "світло", "із", "у", "в", "за",
    "до", "на", "по", "з", "без", "для", "через", "під", "над", "при", "про",
    "як", "то", "від", "поки", "коли", "навіщо", "чому", "аби", "щоб",
    "нібито", "ніби", "раніше", "тоді", "тому", "десь", "цілий",
}
GENDER_CLAUSE_STOP = GENDER_STOP | {
    "що", "який", "яка", "яке", "які", "чий", "чия", "чиє", "чиї", "хто",
    "нього", "неї", "ним", "ними", "тебе", "ніхто", "ні", "та", "і", "ор", "але", "ти", "щоб",
}
# Ukrainian nouns and adverbial participles which happen to match the broad
# past-tense/adjective suffix regexps.  This is deliberately a small,
# reviewable lookalike list rather than a claim that every such word is a noun.
GENDER_LOOKALIKE_NOUNS = {
    "лев", "друзів", "сусідів", "жителів", "тижнів", "моментів", "стосунків",
    "розділи", "кола", "чола", "суперсила", "детектив", "права", "миля",
    "розгублено", "куплені", "футів", "разів", "снеків", "перила", "гнів",
    "рукав", "шансів", "іммігрантів", "учнів", "пазлів", "градусів", "доларів",
    "сантиметрів", "малюків", "компромісів", "займенників", "батьків",
    "спогадів", "скарбів", "невдоволено",
    # plural, so it cannot express the player's gender
    "були", "розділів", "хащів", "світла",
}
def is_gender_word(word):
    """Return whether a Ukrainian word can express the player's gender."""
    low = word.lower()
    return bool(GENDER_WORD.match(low) or GENDER_ADJECTIVE.match(low)
                or low in GENDER_WORDS)


def untagged_gender(text):
    """Return a likely untagged gender form belonging to the player.

    The scan is deliberately clause-bounded.  A broad suffix regexp alone
    produces many false positives on nouns such as «сусідів» and on verbs
    belonging to another pronoun.  A gender-looking word is returned only
    after a short sequence of adverbs/verbs from «ти», stopping at a new
    pronoun, a clause boundary, a name, or sentence punctuation.
    """
    # An existing ukg block is a hard boundary: do not inspect words on the
    # other side of it as though they belonged to the same clause.
    plain = re.sub(r"\{ukg=[^{}]*\}", " ; ", text)
    plain = re.sub(r"\{[^{}]*\}", " ", plain)
    tokens = plain.split()
    strip_chars = ".,;:!?—–()«»\"'’…"
    for i, token in enumerate(tokens):
        cand = token.strip(strip_chars)
        if cand.lower() != "ти" or token.endswith((".", "!", "?", "…", ";", ":")):
            continue
        # In an inverted reporting clause («прошепотів ти, щоб ...») the
        # player's verb precedes the pronoun.  The following subordinate
        # clause can contain another subject's gender-looking verb («почув»).
        if token.endswith(",") and i > 0 and i + 1 < len(tokens):
            previous = tokens[i - 1].strip(strip_chars)
            if (tokens[i + 1].strip(strip_chars).lower() == "щоб"
                    and is_gender_word(previous.lower())):
                return previous
        unknown = 0
        # «ти й твій друг пішли»: a plural verb of a compound subject
        compound = (i + 1 < len(tokens)
                    and tokens[i + 1].strip(strip_chars).lower() in ("й", "і", "та", "з"))
        for j in range(i + 1, min(i + 9, len(tokens))):
            raw = tokens[j]
            cand = raw.strip(strip_chars)
            if not cand:
                break
            low = cand.lower()
            if low in GENDER_CLAUSE_STOP or low in GENDER_LOOKALIKE_NOUNS:
                break
            # A capitalised word is a name (Львів), not a verb; ALL CAPS is
            # shouting.  A comma immediately after «ти» marks a vocative.
            is_name = cand[:1].isupper() and not cand.isupper()
            if is_name:
                if j == i + 1 and raw.endswith(","):
                    continue
                break
            if low in GENDER_FILL:
                if raw.endswith((".", "!", "?", "…", ";", ":")):
                    break
                continue
            previous = tokens[j - 1].strip(strip_chars).lower()
            if (compound and low.endswith(("ли", "лися"))
                    or low == "ніс" and previous in ("у", "в", "на", "за")
                    or low == "один" and previous == "два"):
                break
            if is_gender_word(low):
                return cand
            if raw.endswith((".", "!", "?", "…", ";", ":")):
                break
            # Adverbs and objects may stand before the verb; the word lists
            # cannot name them all, so allow a few unknown words.
            unknown += 1
            if unknown > 2:
                break
    return None

SLASH_PART = re.compile(r"^[а-яіїєґ]+$", re.IGNORECASE)


def slash_gender(text):
    """Return a slash-separated gender alternative about the player, or None."""
    plain = re.sub(r"\{[^{}]*\}", " ", text)
    tokens = plain.split()
    strip_chars = ".,;:!?—–()«»\"'’…"
    for i, raw in enumerate(tokens):
        cand = raw.strip(strip_chars)
        if not 1 <= cand.count("/") <= 3:
            continue
        parts = cand.split("/")
        if not all(SLASH_PART.match(part) for part in parts):
            continue
        near_player = False
        for previous in reversed(tokens[max(0, i - 3):i]):
            if previous.endswith((".", "!", "?", "…", ";", ":")):
                break
            if previous.strip(strip_chars).lower() == "ти":
                near_player = True
                break
        if near_player or any(is_gender_word(part) for part in parts):
            return cand
    return None


PAREN_GENDER = re.compile(r"[А-Яа-яЇїІіЄєҐґ'’]+\(-?[а-яїієґ]{1,3}\)", re.IGNORECASE)


def paren_gender(text):
    """Return a parenthesised gender ending like «пішов(-ла)» or None."""
    match = PAREN_GENDER.search(text)
    return match.group(0) if match else None


FORMAL_PLAYER = re.compile(
    r"(?<!\w)(?:ви|вас|вам|вами|ваш\w*)(?!\w)", re.IGNORECASE)
VAR_PLACEHOLDER = re.compile(r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]")
FORMAL_PLURAL = re.compile(
    r"\b(?:(?:two|three|four|five)(?:\s+\w+)*\s+people|"
    r"you\s+(?:and\s+\w+|two|three|four|five|both|all|guys|kids|children|people)|"
    r"\w+\s+and\s+you|of\s+you|yourselves|"
    r"your\s+(?:group|family|parents|friends|class|team|folks))\b",
    re.IGNORECASE)
FORMAL_YOU = re.compile(r"\byou(?:r|rs|rself|rselves)?\b", re.IGNORECASE)


def player_formal(text, source, speaker):
    """Return the first formal/plural «ви»-word addressed to the player, or None."""
    if not speaker or speaker.casefold() != "narrator":
        return None
    folded_source = VAR_PLACEHOLDER.sub("var", source.casefold())
    if not FORMAL_YOU.search(folded_source) or FORMAL_PLURAL.search(folded_source):
        return None
    plain = re.sub(r"\{[^{}]*\}", " ", text)
    match = FORMAL_PLAYER.search(plain.casefold())
    return match.group(0) if match else None


COND = re.compile(r"\{/?(?:if|elif|else)\b[^{}]*\}")
GLUED = re.compile(r"[^\W\d_](?:\{/?(?:if|elif|else)\b[^{}]*\})+(?=[^\W\d_])")


# Branches which are only a word ending, e.g. «готов{if=f}а{/if}».
COND_ENDINGS = {"а", "я", "е", "є", "и", "і", "ла", "ло", "ли", "на", "не", "ся", "сь",
                "ий", "ій", "ою", "ею", "ась", "ися", "лася", "лись"}


def glued_boundaries(text):
    """Count words glued to a conditional tag, ignoring normal Ukrainian affixes."""
    count = 0
    for match in GLUED.finditer(text):
        before = text[:match.start() + 1]
        left = re.search(r"[^\W\d_]*$", before).group(0)
        right = re.match(r"[^\W\d_]*", text[match.end():]).group(0)
        closing = match.group(0)[1:].startswith("{/")
        # Branches around {else}/{elif} are never shown together; the first one
        # can only glue to the text which follows the whole construct.
        if re.search(r"\{(?:else|elif)\b", match.group(0)):
            end = re.search(r"\{/(?:else|if)\}", text[match.end():])
            if not end or not text[match.end() + end.end():][:1].isalpha():
                continue
        # ending after a closed block: «юрист{/else}а»
        if closing and right.lower() in ("а", "я", "у", "ю"):
            continue
        if closing:
            # the left side is the whole branch: «готов{if=f}а{/if}»
            if before[:-len(left)].endswith("}") and left.lower() in COND_ENDINGS:
                continue
        else:
            # superlative prefix: «най{if=x}більший{/if}»
            if left.lower() in ("най", "щонай", "якнай"):
                continue
            # the right side is the whole branch
            if (text[match.end() + len(right):].startswith("{")
                    and right.lower() in COND_ENDINGS
                    # «не» is a particle unless it follows a consonant stem
                    and right.lower() != "не"):
                continue
        count += 1
    return count


def new_conditional_gluing(source, current):
    """Return whether a translation glues more words to conditional tags than the source."""
    return glued_boundaries(current) > len(GLUED.findall(source))


COND_BRANCH = re.compile(
    r"\{(?:if|elif|else)(?:=[^{}]*)?\}(?P<body>[^{}]*?)"
    r"(?=\{(?:/?(?:if|elif|else))(?:=[^{}]*)?\})")
STRAY_BRANCH = re.compile(r"(?:a|an|the|а|о)", re.IGNORECASE)


def stray_branch(text):
    """Return an article/one-letter conditional branch, or None."""
    for match in COND_BRANCH.finditer(text):
        branch = match.group("body")
        if STRAY_BRANCH.fullmatch(branch):
            return branch
    return None


def restore(translated, source, tokens, cfg=None, speaker=None):
    """Return escaped Ren'Py text, or raise ValueError."""
    if not translated.strip():
        raise ValueError("порожній переклад")
    text = translated.replace("\r", "").replace("\n", " ")
    if not gender_enabled(cfg) and re.search(r"\{ukg=", text):
        raise ValueError("{ukg=...} не можна використовувати, коли gender.enabled=false")
    if gender_enabled(cfg) and ukg_errors(text):
        raise ValueError("некоректний {ukg=...} (треба 3 непорожні форми)")
    if gender_enabled(cfg):
        text = collapse_ukg(text)
    # A model may copy a runtime variable literally instead of its placeholder.
    # Demask only an unambiguous VAR literal, then run the existing validation.
    for ph, original in tokens:
        if (original[:1] == "[" and original != "[[" and text.count(ph) == 0
                and text.count(original) == 1):
            text = text.replace(original, ph)
    for ph, original in tokens:
        if text.count(ph) != 1 and not (replaceable(original, cfg) and ph not in text):
            raise ValueError("втрачено або продубльовано %s" % ph)
    rest = GTAG.sub("", text)
    for ph, _ in tokens:
        rest = rest.replace(ph, "")
    if re.search(r"[\[\]{}\\]", rest):
        raise ValueError("зайві дужки або зворотна коса риска")
    text = text.replace('"', '\\"')
    for ph, original in tokens:
        text = text.replace(ph, original)
    if COND.findall(text) != COND.findall(source):
        raise ValueError("змінено порядок умовних тегів")
    if new_conditional_gluing(source, text):
        raise ValueError("злиплися слова біля умовного тегу")
    if tags_nest(source) and not tags_nest(text):
        raise ValueError("порушено вкладеність тегів")
    stray = stray_branch(text)
    if stray is not None:
        raise ValueError("зайвий артикль/літера в гілці: %s" % stray)
    if re.search(r"\]\s+[.,!?;:]", text):
        raise ValueError("пробіл перед пунктуацією після змінної")
    return text
