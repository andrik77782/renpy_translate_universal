"""Find interface strings in game sources that `renpy translate` does not emit."""
import ast, re

STRING = re.compile(
    r'(?P<q>"""|\'\'\'|"|\'|`)(?P<body>(?:\\.|(?!(?P=q))[^\\])*)(?P=q)', re.S)
MARKED = re.compile(r"(?<![\w.])(?:_|__|_p)\(\s*$")
FSTRING = re.compile(r"(?i)(?<![\w])(?:f|fr|rf)$")
UI_CALL = re.compile(
    r"(?<![\w])(?:Notify|C?Confirm|renpy\.notify|renpy\.input|Character|DynamicCharacter|Tooltip)"
    r"\(\s*(?:prompt\s*=\s*)?$")
SCREEN_TEXT = re.compile(r"(?:^|:\s*)(?:text|textbutton|label|tooltip)\s+$|\b(?:tooltip|alt)\s+$")
BLOCK = re.compile(r"^(?:(?P<screen>screen)\b|(?P<python>(?:init(?:\s+-?\d+)?\s+)?python)\b"
                   r"|(?P<label>label)\b|(?P<tl>translate|style|transform|image)\b)")
# Paths and colour literals. A plain "word/word" phrase such as
# "They/Them" or "he/him" is interface text, not a file path.
FILE_LIKE = re.compile(
    r"^(?:[A-Za-z]:[\\/]|[\\/]|\.{1,2}[\\/])"
    r"|^(?:gui|images?|audio|music|sounds?|sfx|voices?|video|videos|movies?|"
    r"fonts?|scripts?|sprites?|backgrounds?|bgm|characters?|shaders?|assets?)[\\/]"
    r"|^#[0-9a-fA-F]{3,8}$"
    r"|\.(?:png|jpe?g|gif|webp|svg|bmp|ogg|opus|mp3|wav|flac|webm|mp4|ogv|mkv|avi|ttf|otf|rpy|rpym|rpyc|rpymc)$",
    re.I)


# messages for developers, never shown as interface
INTERNAL = re.compile(r"(?:\bprint|\braise\s+\w+|\b\w*(?:Error|Exception)|\b\w+\.(?:error|warn|log|info)|\berror)\s*\(")
SHADER = re.compile(r"\b(?:vertex|fragment)_\d+\s*=\s*$")


def decode(quote, body):
    """Runtime value of a literal, or None if it cannot be evaluated."""
    q = '"""' if quote in ('"""', "`") else quote
    try:
        return ast.literal_eval(q + (body.replace('"', '\\"') if quote == "`" else body) + q)
    except (SyntaxError, ValueError):
        return None


def escape(value):
    return (value.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\t", "\\t"))


def literals(text):
    """Yield (match, line_number, code_before_on_that_line, line_indent_and_code)."""
    i, n, line, start = 0, len(text), 1, 0
    while i < n:
        c = text[i]
        if c == "\n":
            line, start, i = line + 1, i + 1, i + 1
        elif c == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif c in "\"'`":
            m = STRING.match(text, i)
            if not m:
                i += 1
                continue
            yield m, line, text[start:i]
            skipped = m.group(0).count("\n")
            if skipped:
                line += skipped
                start = i + m.group(0).rfind("\n") + 1
            i = m.end()
        else:
            i += 1


def contexts(text):
    """Kind of enclosing block (screen/python/label/tl/None) for every line."""
    result, stack = {}, []
    for no, line in enumerate(text.split("\n"), 1):
        code = line.strip()
        if code and not code.startswith("#"):
            indent = len(line) - len(line.lstrip())
            while stack and indent <= stack[-1][0]:
                stack.pop()
            m = BLOCK.match(code)
            if m and code.endswith(":"):
                stack.append((indent, m.lastgroup))
        result[no] = stack[-1][1] if stack else None
    return result


def looks_like_text(value):
    # lowercase phrases without punctuation are attribute names and variable values
    return bool(re.search(r"[^\W\d_]{2,}", value)) and (
        value.lstrip()[:1].isupper() or value.rstrip().endswith((".", "!", "?", ":"))
    ) and not FILE_LIKE.search(value)


def scan(text):
    """Yield (value, line, confidence, code).

    confidence: "auto", "review", or "blocked" when the game builds the string
    with .format() or +, so an old/new pair can never match it.
    """
    blocks = contexts(text)
    for m, line, before in literals(text):
        value = decode(m.group("q"), m.group("body"))
        if not isinstance(value, str) or not value.strip():
            continue
        fstring = FSTRING.search(before)
        context_before = before[:fstring.start()] if fstring else before
        kind, code = blocks.get(line), before.strip()
        docstring = not context_before.strip() and m.group("q") in ('\"\"\"', "'''")
        if kind == "tl" or docstring or INTERNAL.search(context_before) or SHADER.search(context_before):
            continue
        if MARKED.search(context_before):
            if context_before.rstrip().endswith("_p("):
                # _p() reflows the text, so a copied literal would never match
                confidence = "review"
            else:
                confidence = "auto"
        elif UI_CALL.search(context_before) or (kind == "screen" and SCREEN_TEXT.search(context_before.lstrip())):
            confidence = "auto"
        elif (kind in ("screen", "python") or re.match(r"(?:\$|define\b|default\b)", code)) \
                and looks_like_text(value):
            confidence = "review"
        else:
            continue
        if FILE_LIKE.search(value) or not re.search(r"[^\W\d_]{2,}", value):
            continue
        after = text[m.end():m.end() + 20].lstrip(" \t")
        if fstring or after.startswith((".format(", "+")) or code.endswith("+"):
            confidence = "blocked"
        yield value, line, confidence, code
