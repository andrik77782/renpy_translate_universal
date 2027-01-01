#!/usr/bin/env python3
"""GPU-free end-to-end smoke test for the pipeline CLI.

Run from any directory with: python tools/smoke_test.py
The script uses only the standard library and a loopback fake LLM server.
"""
import argparse
import json
import pickle
import subprocess
import sys
import tempfile
import threading
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Keep this fixture independent from tests/: the smoke script is also runnable alone.
TEMPLATE = '''translate ukrainian start_1a:

    # voice "v/a.ogg"
    # e happy "Hi, [name]! {b}Bold{/b} \\"quote\\"\\nnext"
    voice "v/a.ogg"
    e happy ""

translate ukrainian start_2b:

    # "Cove" "Wait (what)?" with vpunch
    "Cove" "" with vpunch

translate ukrainian start_3c:

    # e "Manual line"
    e "Ручний переклад"

translate ukrainian strings:

    old "Start"
    new ""

    old "gui/icon.png"
    new ""
'''

SDK = '''import sys, pathlib
game, cmd = pathlib.Path(sys.argv[1]) / "game", sys.argv[2]
def unescaped_quotes(line):
    count = 0
    escaped = False
    for char in line:
        if char == '"' and not escaped:
            count += 1
        if char == "\\\\" and not escaped:
            escaped = True
        else:
            escaped = False
    return count
if cmd == "translate":
    f = game / "tl" / "ukrainian" / "script.rpy"
    if not f.exists():
        f.parent.mkdir(parents=True)
        f.write_text(%r, encoding="utf-8")
elif cmd == "lint":
    tl = game / "tl" / "ukrainian"
    for f in sorted(tl.glob("*.rpy")):
        for number, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if unescaped_quotes(line) %% 2 or line.rstrip().endswith("\\\\"):
                print('File "game/tl/ukrainian/%%s", line %%d: could not parse string' %% (f.name, number))
                sys.exit(1)
    sys.exit(0)
''' % TEMPLATE


class FakeLLM(BaseHTTPRequestHandler):
    """Small OpenAI-compatible endpoint; counters are inspected by the script."""

    calls = 0
    rows = 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        payload = json.loads(body["messages"][1]["content"])
        lines = payload["lines"]
        type(self).calls += 1
        type(self).rows += len(lines)
        texts = ["UK " + row["en"] for row in lines]
        if type(self).calls == 1 and texts:
            # The validator must reject this and ask for a retry.
            texts[0] = "lost placeholders {oops"
        schema = (((body.get("response_format") or {}).get("json_schema") or {})
                  .get("schema") or {})
        translations_schema = ((schema.get("properties") or {}).get("translations") or {})
        if translations_schema.get("type") == "object":
            rows = {row["id"]: text for row, text in zip(lines, texts)}
        elif ((translations_schema.get("items") or {}).get("type")) == "string":
            rows = texts
        else:
            rows = [{"id": row["id"], "uk": text} for row, text in zip(lines, texts)]
        content = json.dumps({"translations": rows})
        usage = {"prompt_tokens": len(body["messages"][0]["content"]) // 4,
                 "completion_tokens": len(content) // 4}
        data = json.dumps({"choices": [{"message": {"content": content}}],
                           "usage": usage}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def make_rpa(path, files, key=0x42424242):
    """Write the same tiny RPA-3.0 fixture used by the pipeline tests."""
    blob, index = bytearray(b" " * 34), {}
    for name, data in files.items():
        index[name] = [(len(blob) ^ key, len(data) ^ key, b"")]
        blob += data
    offset = len(blob)
    blob += zlib.compress(pickle.dumps(index, 2))
    blob[:34] = b"RPA-3.0 %016x %08x\n" % (offset, key)
    path.write_bytes(bytes(blob))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def setup_fixture(root, port):
    (root / "steam/game").mkdir(parents=True)
    make_rpa(root / "steam/game/a.rpa", {
        "script.rpy": b"label start:\n",
        "fonts/Fancy-Bold.ttf": b"x",
    })
    (root / "sdk").mkdir()
    (root / "sdk/renpy.py").write_text(SDK, encoding="utf-8")
    (root / "release_README.md").write_text("# Smoke demo\n", encoding="utf-8")
    # FakeLLM answers "UK " + source; those Latin tokens must stay acceptable
    # for the latin gate (short token + common English words from the source).
    write_json(root / "g.json", {"do_not_translate": ["UK", "Wait", "what", "Start"]})
    config = {
        "game_dir": "steam",
        "sdk_dir": "sdk",
        "workspace": "ws",
        "cache": "cache/translations.jsonl",
        "glossary": "g.json",
        "uk_terms": str((ROOT / "assets/tl/uk_terms.rpy").resolve()),
        "fonts_dir": str((ROOT / "assets/fonts").resolve()),
        "build_dir": "build",
        "release_readme": "release_README.md",
        "llm": {"base_url": "http://127.0.0.1:%d/v1" % port, "model": "smoke"},
    }
    write_json(root / "config.json", config)
    return config


class Runner:
    def __init__(self, verbose=False):
        self.verbose = verbose
        self.failures = []

    def process(self, args, timeout=120):
        command = [sys.executable, "-B"] + list(args)
        if self.verbose:
            print("$ " + " ".join(command), flush=True)
        result = subprocess.run(
            command, cwd=ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout)
        if self.verbose:
            if result.stdout:
                print(result.stdout, end="", flush=True)
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr, flush=True)
        return result

    @staticmethod
    def detail(result):
        output = (result.stdout or "") + (result.stderr or "")
        lines = [line for line in output.splitlines() if line.strip()]
        return " | ".join(lines[-4:])[-1200:] or "no output"

    def require_ok(self, result, label):
        if result.returncode != 0:
            raise RuntimeError("%s exited %d: %s" % (label, result.returncode, self.detail(result)))

    def pipeline(self, config, *args, timeout=120):
        return self.process(["pipeline.py"] + list(args) + ["--config", str(config)], timeout=timeout)

    def step(self, name, function):
        try:
            function()
        except Exception as exc:
            self.failures.append(name)
            print("[FAIL] %s: %s" % (name, exc), flush=True)
        else:
            print("[PASS] %s" % name, flush=True)


def verify_all(root):
    tl = root / "ws/game/tl/ukrainian"
    text = (tl / "script.rpy").read_text(encoding="utf-8")
    expected = [
        'e happy "UK Hi, [name]! {b}Bold{/b} \\"quote\\"\\nnext"',
        'voice "v/a.ogg"',
        '"Cove" "UK Wait (what)?" with vpunch',
        'new "UK Start"',
        'new "gui/icon.png"',
    ]
    for fragment in expected:
        if fragment not in text:
            raise AssertionError("missing translation fragment: %r" % fragment)
    for name in ("fonts.rpy", "init_lang.rpy", "uk_terms.rpy"):
        if not (tl / name).is_file():
            raise AssertionError("missing generated file: %s" % name)
    if (root / "steam/game/tl").exists():
        raise AssertionError("original game directory was modified")
    archive_path = root / "build/ukrainian_patch.zip"
    with zipfile.ZipFile(str(archive_path)) as archive:
        if archive.testzip() is not None:
            raise AssertionError("ZIP CRC check failed")
        names = archive.namelist()
        required = {
            "README.md",
            "game/tl/ukrainian/init_lang.rpy",
            "game/tl/ukrainian/fonts/OFL.txt",
        }
        missing = required.difference(names)
        if missing:
            raise AssertionError("ZIP is missing: %s" % sorted(missing))
        if not all(name == "README.md" or name.startswith("game/tl/ukrainian/") for name in names):
            raise AssertionError("ZIP contains an unexpected path")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", action="store_true", help="keep the temporary fixture directory")
    parser.add_argument("--verbose", action="store_true", help="show subprocess output")
    parser.add_argument("--no-unittest", action="store_true", help="skip the final unittest run")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    FakeLLM.calls = 0
    FakeLLM.rows = 0
    runner = Runner(args.verbose)
    server = None
    server_thread = None
    temporary = None
    temporary_root = None
    try:
        server = HTTPServer(("127.0.0.1", 0), FakeLLM)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        temporary = tempfile.TemporaryDirectory(prefix="renpy-smoke-")
        if args.keep:
            # Detach the finalizer so --keep really preserves the directory.
            temporary._finalizer.detach()
        temporary_root = Path(temporary.name)
        config_path = temporary_root / "config.json"
        config = setup_fixture(temporary_root, server.server_port)

        runner.step("compileall", lambda: runner.require_ok(
            runner.process(["-m", "compileall", "-q", "renpy_tl", "qa", "pipeline.py"]), "compileall"))

        def run_all():
            runner.require_ok(runner.pipeline(config_path, "all"), "all")
            verify_all(temporary_root)
            if FakeLLM.calls < 2:
                raise AssertionError("the corrupted first response was not retried")
        runner.step("all", run_all)

        def idempotent_translate():
            script = temporary_root / "ws/game/tl/ukrainian/script.rpy"
            before = FakeLLM.calls
            runner.require_ok(runner.pipeline(config_path, "translate"), "translate")
            script.write_text(TEMPLATE, encoding="utf-8")
            runner.require_ok(runner.pipeline(config_path, "translate"), "repeat translate")
            if FakeLLM.calls != before:
                raise AssertionError("LLM was called again instead of using the cache")
            text = script.read_text(encoding="utf-8")
            if text.count('"UK ') != 3:
                raise AssertionError("cache did not restore three UK rows")
        runner.step("idempotent translate", idempotent_translate)

        runner.step("validate", lambda: runner.require_ok(
            runner.pipeline(config_path, "validate"), "validate"))
        runner.step("scan", lambda: runner.require_ok(
            runner.pipeline(config_path, "scan"), "scan"))

        def qa_dry_run():
            report = temporary_root / "build/qa_report.json"
            if report.exists():
                report.unlink()
            runner.require_ok(runner.pipeline(
                config_path, "qa", "--dry-run", "--backend", "local"), "qa --dry-run")
            if report.exists():
                raise AssertionError("qa --dry-run wrote qa_report.json")
        runner.step("qa dry-run", qa_dry_run)

        def manifest_update():
            runner.require_ok(runner.pipeline(config_path, "manifest", "--update"), "manifest --update")
            if not (temporary_root / "cache/source_manifest.json").is_file():
                raise AssertionError("source manifest was not created")
        runner.step("manifest update", manifest_update)
        runner.step("manifest report", lambda: runner.require_ok(
            runner.pipeline(config_path, "manifest"), "manifest"))
        runner.step("cache-status", lambda: runner.require_ok(
            runner.pipeline(config_path, "cache-status"), "cache-status"))

        def build_without_readme():
            config.pop("release_readme", None)
            write_json(config_path, config)
            runner.require_ok(runner.pipeline(config_path, "build", "--allow-partial"), "build")
            with zipfile.ZipFile(str(temporary_root / "build/ukrainian_patch.zip")) as archive:
                if "README.md" in archive.namelist():
                    raise AssertionError("ZIP still contains README.md")
        runner.step("build without release_readme", build_without_readme)

        if not args.no_unittest:
            def unittest_run():
                result = runner.process(["-m", "unittest", "discover", "-s", "tests"], timeout=180)
                runner.require_ok(result, "unittest")
                if "OK" not in (result.stdout or "") + (result.stderr or ""):
                    raise AssertionError("unittest output does not contain OK")
            runner.step("unittest", unittest_run)
    except Exception as exc:
        runner.failures.append("setup")
        print("[FAIL] setup: %s" % exc, flush=True)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if server_thread is not None:
            server_thread.join(timeout=2)
        if temporary is not None:
            if args.keep:
                print("Temporary directory kept: %s" % temporary_root, flush=True)
            else:
                temporary.cleanup()

    if runner.failures:
        print("SMOKE: FAIL", flush=True)
        return 1
    print("SMOKE: OK", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
