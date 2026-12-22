"""Run the app locally and check it with the real dataset and, optionally, the real AI: for any local test of the app.

Usage: uv run python .claude/skills/update-mcp/local_check.py [<target>] [--page <path>[=<text>]]...
                                                                [--ask <question>]... [--eval <cases.json>]
                                                                [--model <model>] [--effort <effort>] [--log <file>]
Run from the repository root (in /update-mcp, after pin.py). Starts the app on a free local port with the MCP server
in-process (its log goes to --log), waits up to 10 minutes for "Dataset loaded" (the server may download the dataset),
then prints one "PASS|FAIL <check>: <detail>" line per check: /healthz, the About page shows anki-addons-mcp <target>
(only with a target), the home, search and addon pages, every --page (200 and, with =<text>, the text), and every --ask
question asked as the admin (password ANKI_CATALOG_ADMIN_TOKEN from .env). Then "cost: ..." lines from
/admin/questions.jsonl and the total.
--eval asks every question of a test set (eval_cases.json; its format in eval_grade.py) as the admin, four at a time,
and prints one "PASS|FAIL eval <question>" line per case, the score and the cost: it measures the quality of the AI
answers. --model and --effort set ANKI_CATALOG_MODEL and ANKI_CATALOG_EFFORT of the app, e.g. to compare settings.
A --page path may have a query: the text starts at the "=" after the last parameter's value, e.g.
--page "/search?lang=Python=Language: Python".
It always stops the app. At most 3 --ask: each costs a few cents of Claude credits, and more need the user's OK.
Exits 0 when all checks and eval cases pass, 1 otherwise.
"""
import argparse
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1] / "deploy"))
from eval_grade import Case, load_cases, report
from host import Check
from smoke import about, answer, contains, env_value, fetch, health, ok_status, page_spec, parse_sse

MAX_QUESTIONS = 3
EVAL_WORKERS = 4
EFFORTS = ("low", "medium", "high", "xhigh", "max")
ADDON = 1374772155  # Image Occlusion Enhanced
TOKEN_VAR = "ANKI_CATALOG_ADMIN_TOKEN"
READY = "Dataset loaded"
FAILED = ("Warm-up failed", "Traceback")
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def app_version() -> str:
    match = re.search(r'__version__ = "([^"]+)"', Path("src/anki_addons_catalog/__init__.py").read_text())
    return match.group(1) if match else "?"


def startup(log: str) -> str | None:
    """"ready", "failed" or None (still starting), from the app's log so far."""
    if READY in log:
        return "ready"
    if any(marker in log for marker in FAILED):
        return "failed"
    return None


def in_process(log: str) -> Check:
    server = next((line.split("MCP server: ", 1)[1] for line in log.splitlines() if "MCP server: " in line), None)
    return server == "in-process", f"MCP server: {server}"


def costs(jsonl: str) -> tuple[list[str], float]:
    """One line per question the app logged (outcome, cost and query) and the total cost in USD."""
    questions = [json.loads(line) for line in jsonl.splitlines() if line.strip()]
    lines = [f"cost: ${q.get('cost_usd') or 0:.4f} {q.get('outcome')} {q.get('query')!r}" for q in questions]
    return lines, sum(q.get("cost_usd") or 0 for q in questions)


def wait_ready(process: subprocess.Popen[bytes], log_file: Path, timeout: float = 600) -> Check:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = startup(log_file.read_text(errors="replace"))
        if state == "ready":
            return True, "dataset loaded"
        if state == "failed" or process.poll() is not None:
            return False, f"the app failed to start (exit {process.poll()}); see {log_file}"
        time.sleep(5)
    return False, f"no '{READY}' after {timeout:.0f} s; see {log_file}"


def ask_url(question: str, filters: str = "") -> str:
    return f"/api/ask?q={urllib.parse.quote_plus(question)}" + (f"&{filters}" if filters else "")


def ask_cases(site: str, cases: list[Case], auth: dict[str, str]) -> list[tuple[str, Check]]:
    """Asks the eval questions; only failed requests are checks here, the answers are graded from the question log."""
    def ask(case: Case) -> tuple[str, Check]:
        status, body = fetch(site + ask_url(case.question, case.filters), auth, timeout=300)
        return f"ask {case.name}", (status == 200, f"HTTP {status}" if status == 200 else f"HTTP {status}: {body[:200]}")

    with ThreadPoolExecutor(EVAL_WORKERS) as pool:
        return [result for result in pool.map(ask, cases) if not result[1][0]]


def checks(site: str, target: str | None, pages: list[str], questions: list[str], auth: dict[str, str],
           log: str) -> list[tuple[str, Check]]:
    def get(path: str, headers: dict[str, str] | None = None, timeout: int = 60) -> tuple[int, str]:
        return fetch(site + path, headers or {}, timeout)

    results = [("in-process", in_process(log)),
               ("healthz", health(*get("/healthz"), app_version()))]
    if target:
        results.append((f"about: anki-addons-mcp {target}", about(*get("/about"), target)))
    results += [("home", contains(*get("/"), "Highest rated", "'Highest rated'")),
                ("search", contains(*get("/search?q=image+occlusion"), 'class="card"', "cards")),
                ("addon page", ok_status(*get(f"/addon/{ADDON}")))]
    for spec in pages:
        path, text = page_spec(spec)
        results.append((f"page {path}", contains(*get(path), text, repr(text)) if text else ok_status(*get(path))))
    for question in questions:
        status, body = get(ask_url(question), auth, timeout=180)
        result: Check = answer(parse_sse(body), TOKEN_VAR) if status == 200 else (False, f"HTTP {status}: {body[:200]}")
        results.append((f"ask {question!r}", result))
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("target", nargs="?", help="the anki-addons-mcp version the About page must show")
    parser.add_argument("--page", action="append", default=[])
    parser.add_argument("--ask", action="append", default=[])
    parser.add_argument("--eval", type=Path, help="a test question set, e.g. .claude/skills/update-mcp/eval_cases.json")
    parser.add_argument("--model", help="ANKI_CATALOG_MODEL of the app, e.g. haiku or sonnet")
    parser.add_argument("--effort", choices=EFFORTS, help="ANKI_CATALOG_EFFORT of the app")
    parser.add_argument("--log", default=str(Path(tempfile.gettempdir()) / "local-check-app.log"))
    args = parser.parse_args()
    try:
        for spec in args.page:
            page_spec(spec)
    except ValueError as e:
        print(f"FAIL page: {e}")
        return 1
    if len(args.ask) > MAX_QUESTIONS:
        print(f"FAIL ask: {len(args.ask)} questions; at most {MAX_QUESTIONS} without asking the user")
        return 1
    cases: list[Case] = []
    if args.eval:
        try:
            cases = load_cases(args.eval)
        except ValueError as e:
            print(f"FAIL eval: {e}")
            return 1
    auth: dict[str, Any] = {}
    if args.ask or cases:
        password = env_value(Path(".env").read_text(), TOKEN_VAR) if Path(".env").exists() else None
        if not password:
            print(f"FAIL ask: no {TOKEN_VAR} in .env")
            return 1
        auth = {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}
    port, log_file = free_port(), Path(args.log)
    env = {**os.environ, "ANKI_CATALOG_MCP_URL": ""}  # the MCP server in-process, as in production
    if args.model:
        env["ANKI_CATALOG_MODEL"] = args.model
    if args.effort:
        env["ANKI_CATALOG_EFFORT"] = args.effort
    with log_file.open("wb") as log:
        process = subprocess.Popen(["uv", "run", "anki-addons-catalog", "--port", str(port)], stdout=log,
                                   stderr=subprocess.STDOUT, env=env, start_new_session=True)
    print(f"app: http://127.0.0.1:{port}, log {log_file}")
    try:
        ready = wait_ready(process, log_file)
        results = [("startup", ready)]
        if ready[0]:
            site = f"http://127.0.0.1:{port}"
            results += checks(site, args.target, args.page, args.ask, auth, log_file.read_text(errors="replace"))
            if cases:
                print(f"eval: asking {len(cases)} questions, {EVAL_WORKERS} at a time")
                results += ask_cases(site, cases, auth)
        summary: list[str] = []
        if (args.ask or cases) and ready[0]:
            status, body = fetch(f"http://127.0.0.1:{port}/admin/questions.jsonl", auth)
            lines, total = costs(body) if status == 200 else ([f"cost: cannot read the question log (HTTP {status})"], 0.0)
            summary += [*lines, f"cost total: ${total:.4f}"]
            if cases:
                records = [json.loads(line) for line in body.splitlines() if line.strip()] if status == 200 else []
                graded, eval_lines = report(cases, records)
                results += graded
                summary += eval_lines
        ok = all(ok for _, (ok, _) in results)
        for name, (passed, detail) in results:
            print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}")
        if summary:
            print("\n".join(summary))
        return 0 if ok else 1
    finally:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)


if __name__ == "__main__":
    sys.exit(main())
