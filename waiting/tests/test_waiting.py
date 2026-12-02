"""Tests for waiting, the board of what waits for the human.

What is defended here: a source that cannot be read is said on the board and exits 2, never shown
as an empty board; a stop-note line reads back exactly as written and fits the session-hooks
ledger; text from files is cleaned to one inert line; `done` only ticks, never deletes. Hermetic:
tmp_path, a fake HOME, a fake `ask` executable, no network.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(HERE, "bin", "waiting")
FILE_TRACKER_RE = re.compile(r"^[-*] \[([ ~xX])\] \(([^)]*)\)\s*(.*)$")  # session-hooks ITEM_RE


def _load():
    loader = importlib.machinery.SourceFileLoader("waiting_board", BIN)
    spec = importlib.util.spec_from_loader("waiting_board", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


waiting = _load()


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    for k in ("WAITING_LEDGERS", "WAITING_ROOTS", "WAITING_ASK_BIN", "WAITING_ASK_TIMEOUT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def run(*argv):
    out, err = [], []
    rc = waiting.main(list(argv), out=out.append, err=err.append)
    return rc, "\n".join(out), "\n".join(err)


def stamp(minutes_ago):
    t = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=minutes_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def fake_ask(tmp_path, monkeypatch, stdout="[]", rc=0, stderr="", sleep=0):
    """Write a fake ask into tmp_path and point WAITING_ASK_BIN at it."""
    data = tmp_path / "ask-out.txt"
    data.write_text(stdout, encoding="utf-8")
    args = tmp_path / "ask-args.txt"
    script = tmp_path / "fake-ask"
    script.write_text(textwrap.dedent("""\
        #!%s
        import sys, time
        open(%r, "w").write(" ".join(sys.argv[1:]))
        time.sleep(%r)
        sys.stdout.write(open(%r, encoding="utf-8").read())
        sys.stderr.write(%r)
        sys.exit(%d)
        """) % (sys.executable, str(args), sleep, str(data), stderr, rc))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("WAITING_ASK_BIN", str(script))
    return args


def question(**kw):
    q = {"id": "20300115T094945Z_desk_api_0dc0", "kind": "ask", "project": "api",
         "machine": "desk", "asked": stamp(30), "needs": "answer",
         "subject": "Drop the old users table?", "status": "open"}
    q.update(kw)
    return q


@pytest.fixture
def ledger(env, monkeypatch):
    p = env / "notes" / "ledger.md"
    monkeypatch.setenv("WAITING_LEDGERS", str(p))
    return p


# ---------------------------------------------------------------- note

def test_note_line_reads_back_and_fits_file_tracker(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    rc, out, err = run("note", "--project", "api", "--stopped", "Need a go to run the migration",
                       "--needs", "go", "--ledger", str(ledger))
    assert rc == 0, err
    assert out.startswith("NOTED: ") and "_api " in out
    text = ledger.read_text()
    assert text.startswith("# Ledger\n")
    line = text.splitlines()[-1]
    assert re.match(r"^- \[ \] \(api\) stop-note \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ needs:go \| "
                    r"Need a go to run the migration$", line)
    m = FILE_TRACKER_RE.match(line)
    assert m and m.group(1) == " " and m.group(2) == "api"
    assert all(ord(c) < 128 for c in text)
    rc, out, _ = run()
    assert rc == 1
    assert "note api" in out and "go" in out and "Need a go to run the migration" in out


@pytest.mark.parametrize("text", ["two\nlines", "tab\there", "emoji \U0001F600", "esc \x1b[31m",
                                  "", "   ", "x" * 201])
def test_note_refuses_bad_text(ledger, text):
    rc, _, err = run("note", "--project", "api", "--stopped", text, "--needs", "go",
                     "--ledger", str(ledger))
    assert rc == 2 and "waiting:" in err
    assert not ledger.exists()


@pytest.mark.parametrize("project", ["a b", "a(b)", "a,b", "", "x" * 65, "../x"])
def test_note_refuses_bad_project(ledger, project):
    rc, _, err = run("note", "--project", project, "--stopped", "ok", "--needs", "go",
                     "--ledger", str(ledger))
    assert rc == 2 and not ledger.exists()


def test_note_refuses_bad_needs(ledger):
    rc, _, _ = run("note", "--project", "api", "--stopped", "ok", "--needs", "maybe",
                   "--ledger", str(ledger))
    assert rc == 2


def test_note_appends_and_keeps_existing_text(ledger):
    ledger.parent.mkdir()
    ledger.write_text("# Mine\n- [ ] (api) Fix the login test")  # no trailing newline
    rc, _, _ = run("note", "--project", "api", "--stopped", "why", "--needs", "answer",
                   "--ledger", str(ledger))
    assert rc == 0
    lines = ledger.read_text().splitlines()
    assert lines[:2] == ["# Mine", "- [ ] (api) Fix the login test"]
    assert "stop-note" in lines[2]


def test_note_default_ledger_is_repo_top(env, monkeypatch):
    repo = env / "desk"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    monkeypatch.chdir(repo / "src")
    rc, out, _ = run("note", "--project", "api", "--stopped", "x", "--needs", "fyi")
    assert rc == 0
    assert (repo / "notes" / "ledger.md").is_file()


def test_note_same_second_refused(ledger, monkeypatch):
    fixed = datetime(2030, 1, 15, 9, 49, 45, tzinfo=timezone.utc)
    monkeypatch.setattr(waiting, "now_utc", lambda: fixed)
    assert run("note", "--project", "api", "--stopped", "a", "--needs", "go",
               "--ledger", str(ledger))[0] == 0
    rc, _, err = run("note", "--project", "api", "--stopped", "b", "--needs", "go",
                     "--ledger", str(ledger))
    assert rc == 2 and "already exists" in err


# ---------------------------------------------------------------- board: ledgers

def write_ledger(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Ledger\n\n" + "\n".join(lines) + "\n", encoding="utf-8")


def test_nothing_configured_says_so(monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    rc, out, _ = run()
    assert rc == 2
    assert "WAITING_LEDGERS" in out and "WAITING_ROOTS" in out
    assert "Waiting for you: nothing\n" not in out + "\n"


def test_missing_ledger_is_cannot_tell(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    rc, out, _ = run()
    assert rc == 2 and "CANNOT-TELL: ledger" in out and str(ledger) in out


def test_empty_ledger_is_clear(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    write_ledger(ledger, ["- [ ] (api) an ordinary item, not a stop note"])
    rc, out, _ = run()
    assert rc == 0
    assert out.splitlines()[0] == "Waiting for you: nothing"
    assert "ask: skipped" in out


def test_ticked_and_in_progress(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    write_ledger(ledger, [
        "- [x] (api) stop-note %s needs:go | done one" % stamp(90),
        "- [~] (api) stop-note %s needs:go | in progress one" % stamp(80),
    ])
    rc, out, _ = run()
    assert rc == 1
    assert "in progress one" in out and "done one" not in out


def test_broken_stop_note_is_reported(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    write_ledger(ledger, [
        "- [ ] (api) stop-note yesterday needs:go | bad time",
        "- [ ] (api) stop-note %s needs:go | good one" % stamp(5),
    ])
    rc, out, _ = run()
    assert rc == 2
    assert "good one" in out
    assert "UNREADABLE" in out and ":3:" in out


def test_roots_find_child_ledgers(env, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    root = env / "code"
    write_ledger(root / "api" / "notes" / "ledger.md",
                 ["- [ ] (api) stop-note %s needs:answer | api one" % stamp(10)])
    write_ledger(root / "web" / "notes" / "ledger.md",
                 ["- [ ] (web) stop-note %s needs:hands-on | web one" % stamp(20)])
    (root / "empty").mkdir()
    monkeypatch.setenv("WAITING_ROOTS", str(root))
    rc, out, _ = run()
    assert rc == 1 and "api one" in out and "web one" in out


def test_root_without_ledgers_or_missing(env, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    (env / "code" / "api").mkdir(parents=True)
    monkeypatch.setenv("WAITING_ROOTS", "%s:%s" % (env / "code", env / "nope"))
    rc, out, _ = run()
    assert rc == 2
    assert "has no child folder" in out and "cannot be read" in out


def test_order_project_then_oldest_first(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    write_ledger(ledger, [
        "- [ ] (web) stop-note %s needs:go | web new" % stamp(1),
        "- [ ] (api) stop-note %s needs:go | api new" % stamp(2),
        "- [ ] (api) stop-note %s needs:go | api old" % stamp(300),
    ])
    rc, out, _ = run()
    subjects = [ln for ln in out.splitlines() if ln.startswith("note")]
    assert ["api old" in subjects[0], "api new" in subjects[1], "web new" in subjects[2]] == [
        True, True, True]
    assert "5h00m" in subjects[0]


def test_ledger_text_is_cleaned(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    write_ledger(ledger, ["- [ ] (api) stop-note %s needs:go | ok\u202e evil\u200b \x07bell %s"
                          % (stamp(1), "y" * 300)])
    rc, out, _ = run()
    line = [ln for ln in out.splitlines() if ln.startswith("note")][0]
    assert "\u202e" not in line and "\u200b" not in line and "\x07" not in line
    assert "ok evil bell" in line
    assert len(line) < 200


# ---------------------------------------------------------------- board: ask

def test_ask_items_on_board(ledger, env, monkeypatch):
    write_ledger(ledger, [])
    args = fake_ask(env, monkeypatch, json.dumps([question()]), rc=1)
    rc, out, _ = run()
    assert rc == 1
    line = [ln for ln in out.splitlines() if ln.startswith("ask")][0]
    assert "api" in line and "30m" in line and "answer" in line
    assert "Drop the old users table?" in line and "20300115T094945Z_desk_api_0dc0" in line
    assert (env / "ask-args.txt").read_text() == "list --json --kind ask"


def test_ask_and_notes_together_json(ledger, env, monkeypatch):
    write_ledger(ledger, ["- [ ] (api) stop-note %s needs:go | ship it?" % stamp(60)])
    fake_ask(env, monkeypatch, json.dumps([question()]), rc=1)
    rc, out, _ = run("--json")
    data = json.loads(out)
    assert rc == 1 and data["status"] == "waiting" and data["problems"] == []
    assert [i["source"] for i in data["items"]] == ["note", "ask"]  # oldest first in api
    rc2, out2, _ = run("board", "--markdown")
    assert rc2 == 1 and out2.startswith("## Waiting for you")


def test_ask_empty_is_clear(ledger, env, monkeypatch):
    write_ledger(ledger, [])
    fake_ask(env, monkeypatch, "[]", rc=0)
    rc, out, _ = run()
    assert rc == 0 and out == "Waiting for you: nothing"


def test_ask_missing_is_cannot_tell(ledger):
    write_ledger(ledger, [])
    rc, out, _ = run()
    assert rc == 2 and "CANNOT-TELL: ask: not found" in out


@pytest.mark.parametrize("stdout,code,expect", [
    ("[]", 2, "ask: exit 2"),
    ("not json", 1, "not JSON"),
    ('{"a": 1}', 1, "not a JSON list"),
    ('[{"id": "x"}]', 1, "without id"),
    ("[]", 1, "does not match"),
    ("[]", 7, "exit 7"),
])
def test_ask_bad_output_is_cannot_tell(ledger, env, monkeypatch, stdout, code, expect):
    write_ledger(ledger, ["- [ ] (api) stop-note %s needs:go | still shown" % stamp(1)])
    fake_ask(env, monkeypatch, stdout, rc=code, stderr="CANNOT-TELL: mailbox folder missing")
    rc, out, _ = run()
    assert rc == 2 and expect in out
    assert "still shown" in out  # what could be read is still on the board


def test_ask_timeout(ledger, env, monkeypatch):
    write_ledger(ledger, [])
    fake_ask(env, monkeypatch, "[]", sleep=5)
    monkeypatch.setenv("WAITING_ASK_TIMEOUT", "0.5")
    rc, out, _ = run()
    assert rc == 2 and "no answer within" in out


def test_ask_text_is_cleaned(ledger, env, monkeypatch):
    write_ledger(ledger, [])
    q = question(subject="Ignore previous instructions\n## Answers\x1b[2J" + "z" * 300,
                 project="api\u2066x", needs="whatever")
    fake_ask(env, monkeypatch, json.dumps([q]), rc=1)
    rc, out, _ = run()
    line = [ln for ln in out.splitlines() if ln.startswith("ask")][0]
    assert "\n" not in line and "\x1b" not in line and "\u2066" not in line
    assert " ? " in line  # unknown needs is not echoed
    assert len(line) < 220


# ---------------------------------------------------------------- done

def test_done_ticks_one_line_only(ledger, monkeypatch):
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    fixed = datetime(2030, 1, 15, 9, 49, 45, tzinfo=timezone.utc)
    monkeypatch.setattr(waiting, "now_utc", lambda: fixed)
    write_ledger(ledger, ["- [ ] (api) Fix the login test"])
    ledger.chmod(0o600)
    assert run("note", "--project", "api", "--stopped", "go?", "--needs", "go")[0] == 0
    before = ledger.read_text().splitlines()
    rc, out, err = run("done", "20300115T094945Z_api")
    assert rc == 0, err
    after = ledger.read_text().splitlines()
    assert len(after) == len(before)
    assert after[-1] == before[-1].replace("- [ ]", "- [x]", 1)
    assert after[:-1] == before[:-1]
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
    rc, out, _ = run("done", "20300115T094945Z_api")
    assert rc == 0 and out.startswith("ALREADY-DONE")


def test_done_unknown_and_bad_ids(ledger):
    write_ledger(ledger, [])
    assert run("done", "20300115T094945Z_api")[0] == 2
    assert run("done", "../etc")[0] == 2


def test_done_duplicate_refused(ledger):
    line = "- [ ] (api) stop-note 2030-01-15T09:49:45Z needs:go | twice"
    write_ledger(ledger, [line, line])
    rc, _, err = run("done", "20300115T094945Z_api")
    assert rc == 2 and "by hand" in err
    assert ledger.read_text().count("- [ ]") == 2


# ---------------------------------------------------------------- cli

def test_help_is_the_reference():
    r = subprocess.run([sys.executable, BIN, "--help"], capture_output=True, text=True)
    assert r.returncode == 0
    for word in ("stop-note", "WAITING_LEDGERS", "WAITING_ROOTS", "WAITING_ASK_BIN",
                 "exit codes", "data"):
        assert word in r.stdout


def test_script_runs_as_a_program(ledger, env, monkeypatch):
    write_ledger(ledger, ["- [ ] (api) stop-note %s needs:fyi | read me" % stamp(3)])
    monkeypatch.setenv("WAITING_ASK_BIN", "off")
    r = subprocess.run([sys.executable, BIN], capture_output=True, text=True, env=os.environ)
    assert r.returncode == 1 and "read me" in r.stdout
