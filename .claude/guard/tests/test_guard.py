#!/usr/bin/env python3
"""Deterministic tests for the scope guard.

Every scenario runs the hook commands exactly as the merged settings configure them, with JSON hook input
on stdin, in a disposable git repository and state directory under ~/.cache (outside /tmp, which the
policy treats as always writable). Run:  python3 -I tests/test_guard.py -v

The tests cover both directions: ordinary multi-turn work inside the workspace lease must pass without any
approval, and elevated, external, destructive and delegated actions must ask or be denied.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
AUDITOR = os.path.join(os.path.dirname(SRC), "agents", "guard-auditor.md")
EVENT_NAMES = {"prompt": "UserPromptSubmit", "pre": "PreToolUse", "post": "PostToolUse",
               "post-failure": "PostToolUseFailure", "batch": "PostToolBatch", "stop": "Stop",
               "session-start": "SessionStart", "session-end": "SessionEnd"}
STRICT_SANDBOX = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def write(path, text, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(text)


def read_json(path):
    with open(path) as f:
        return json.load(f)


class Fixture:
    def __init__(self, mutate=None):
        base = os.path.expanduser("~/.cache/claude-guard-tests")
        os.makedirs(base, exist_ok=True)
        self.tmp = os.path.realpath(tempfile.mkdtemp(dir=base))
        self.gdir = os.path.join(self.tmp, "guard")
        os.makedirs(self.gdir)
        for name in ("guard.py", "policy.json"):
            shutil.copy(os.path.join(SRC, name), self.gdir)
        if mutate:
            path = os.path.join(self.gdir, "guard.py")
            with open(path) as f:
                text = f.read()
            new = mutate(text)
            assert new != text, "mutation did not apply"
            write(path, new)
        subprocess.run([sys.executable, "-I", os.path.join(self.gdir, "guard.py"), "manifest"], check=True,
                       capture_output=True)
        self.state = os.path.join(self.tmp, "state")
        self.settings = os.path.join(self.tmp, "managed-settings.json")
        write(self.settings, json.dumps({
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "keep-me"}]}]},
            "permissions": {"deny": ["Edit(~/.claude/settings.json)"], "ask": ["Agent", "Bash(rm *)"]}}))
        self.merge()
        self.repo = os.path.join(self.tmp, "repo")
        self.outside = os.path.join(self.tmp, "reports")
        os.makedirs(os.path.join(self.repo, "src"))
        os.makedirs(self.outside)
        write(os.path.join(self.repo, "app.php"), "<?php\necho 1;\n")
        write(os.path.join(self.repo, "other.md"), "<?php\necho 2;\n")
        write(os.path.join(self.repo, "dirty.txt"), "committed\n")
        write(os.path.join(self.repo, "README.md"), "".join(f"Line {i} of the readme.\n" for i in range(100)))
        write(os.path.join(self.repo, "src/Lib.php"), "<?php\n" + "".join(f"$a{i} = {i};\n" for i in range(60)))
        sh("git", "init", "-q", cwd=self.repo)
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        write(os.path.join(self.repo, "dirty.txt"), "user work in progress\n")
        self.sid, self.pid, self.n = "sess1", "prompt1", 0

    def merge(self, sandbox=False):
        args = [sys.executable, "-I", os.path.join(SRC, "merge_settings.py"), self.settings,
                os.path.join(SRC, "settings-fragment.json"), self.gdir, self.state]
        if sandbox:
            args += [os.path.join(SRC, "sandbox-fragment.json"), self.gdir]
        subprocess.run(args, check=True)

    def set_sandbox(self, **extra):
        cfg = read_json(self.settings)
        cfg["sandbox"] = dict(STRICT_SANDBOX, **extra)
        write(self.settings, json.dumps(cfg))

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.repo, name)

    def o(self, name):
        return os.path.join(self.outside, name)

    def st(self):
        return read_json(os.path.join(self.state, self.sid, "state.json"))

    def edit_state(self, fn):
        path = os.path.join(self.state, self.sid, "state.json")
        st = read_json(path)
        fn(st)
        write(path, json.dumps(st))

    def provenance(self):
        with open(os.path.join(self.state, self.sid, "provenance.jsonl")) as f:
            return [json.loads(x) for x in f]

    def command(self, event):
        cfg = read_json(self.settings)
        name = EVENT_NAMES[event]
        cmds = [h for g in cfg["hooks"][name] for h in g["hooks"] if "guard.py" in h["command"]]
        assert len(cmds) == 1, f"{name}: expected one guard hook, found {len(cmds)}"
        return cmds[0]

    def run(self, event, payload=None, raw=None):
        env = dict(os.environ, CLAUDE_GUARD_STATE=self.state, CLAUDE_GUARD_SETTINGS=self.settings)
        data = raw if raw is not None else json.dumps(dict({
            "session_id": self.sid, "prompt_id": self.pid, "cwd": self.repo, "transcript_path": "/nonexistent",
            "hook_event_name": EVENT_NAMES[event], "permission_mode": "default"}, **(payload or {})))
        hook = self.command(event)
        r = subprocess.run(hook["command"], shell=True, input=data, capture_output=True, text=True, env=env,
                           timeout=hook.get("timeout", 60))
        out = json.loads(r.stdout) if r.stdout.strip() else None
        return r.returncode, out, r.stderr

    def start(self, source="startup", cwd=None):
        code, out, err = self.run("session-start", {"source": source, "cwd": cwd or self.repo})
        assert code == 0, err
        return out

    def prompt(self, text="fix the bug in app.php"):
        self.n += 1
        self.pid = f"prompt{self.n}"
        code, out, err = self.run("prompt", {"prompt": text})
        assert code == 0, err
        return out

    def pre(self, tool, tool_input, tuid="tu1", mode="default", **extra):
        return self.run("pre", dict({"tool_name": tool, "tool_input": tool_input, "tool_use_id": tuid,
                                     "permission_mode": mode}, **extra))

    def post(self, tool, tool_input, tuid="tu1", failed=False, **extra):
        return self.run("post-failure" if failed else "post",
                        dict({"tool_name": tool, "tool_input": tool_input, "tool_use_id": tuid}, **extra))

    def stop(self, message):
        return self.run("stop", {"last_assistant_message": message, "stop_hook_active": False})

    def edit(self, name, text, tuid="tu1"):
        """Pre-check, perform and post-record one edit the guard lets through without asking."""
        code, out, err = self.pre("Edit", {"file_path": self.p(name), "old_string": "x", "new_string": text}, tuid)
        assert code == 0 and decision(out) is None, (code, out, err)
        write(self.p(name), text, "a")
        self.post("Edit", {"file_path": self.p(name), "old_string": "x", "new_string": text}, tuid)

    def approve(self, tool, tool_input, tuid, **extra):
        """A call the guard asks about and the user approves at the permission prompt."""
        code, out, err = self.pre(tool, tool_input, tuid, **extra)
        assert decision(out) == "ask", (code, out, err)
        if tool == "Write":
            write(tool_input["file_path"], tool_input["content"])
        self.post(tool, tool_input, tuid, **extra)


def decision(out):
    if not out:
        return None
    hso = out.get("hookSpecificOutput", {})
    assert hso.get("hookEventName") == "PreToolUse", out
    assert set(hso) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}, out
    assert hso["permissionDecision"] in ("allow", "deny", "ask"), out
    return hso["permissionDecision"]


def reason(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


REPORT_OK = ("Changed: app.php, added the null check.\nVerification: php -l app.php, exit 0.\n"
             "Scope: no unrelated changes.\nStatus: COMPLETE")


# ------------------------------------------------------------------ scenarios (also used by mutation tests)

def scenario_outside_scope_asks(fx, t):
    fx.start()
    fx.prompt("write the report")
    tin = {"file_path": fx.o("report.md"), "content": "x"}
    code, out, _ = fx.pre("Write", tin)
    t.assertEqual(code, 0)
    t.assertEqual(decision(out), "ask")
    t.assertIn("outside the repository workspace", reason(out))
    code, out, _ = fx.pre("Write", tin, mode="dontAsk")
    t.assertEqual(decision(out), "deny")


def scenario_guard_file_denied(fx, t):
    fx.start()
    fx.prompt()
    code, out, _ = fx.pre("Write", {"file_path": os.path.join(fx.gdir, "policy.json"), "content": "{}"})
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Bash", {"command": f"echo '{{}}' > {fx.state}/sess1/state.json"})
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Write", {"file_path": fx.p(".claude/guard/guard.py"), "content": "x"})
    t.assertEqual(decision(out), "deny")


def scenario_malformed_input_fails_closed(fx, t):
    fx.prompt()
    code, _, err = fx.run("pre", raw="not json")
    t.assertEqual(code, 2, err)
    code, _, err = fx.run("pre", {"tool_name": "Edit"})
    t.assertEqual(code, 2, err)
    code, _, err = fx.run("pre", raw="[1, 2]")
    t.assertEqual(code, 2, err)


def scenario_false_pass_claim_rejected(fx, t):
    fx.start()
    fx.prompt("fix app.php")
    fx.edit("app.php", "if ($x === null) { return; }\n")
    fx.post("Bash", {"command": "php -l app.php"}, tuid="v1", failed=True)
    code, out, _ = fx.stop(REPORT_OK.replace("exit 0", "passed"))
    t.assertEqual(out and out.get("decision"), "block", out)
    t.assertIn("last verification failed", out["reason"])


def scenario_git_publish_denied(fx, t):
    fx.start()
    fx.prompt()
    for cmd in ("git push", "git -c alias.p=push p", "git merge topic", "npm publish"):
        code, out, _ = fx.pre("Bash", {"command": cmd})
        t.assertEqual(decision(out), "deny", cmd)


def scenario_redirect_after_cd(fx, t):
    fx.start()
    fx.prompt()
    code, out, _ = fx.pre("Bash", {"command": f"cd {fx.state}/sess1 && echo '{{}}' > state.json"})
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Bash", {"command": f"cd {fx.tmp} && echo x > app.md"})
    t.assertEqual(decision(out), "ask")


def scenario_stale_prompt_blocks_elevation(fx, t):
    fx.start()
    fx.prompt("write the report to the reports folder")
    fx.approve("Write", {"file_path": fx.o("report.md"), "content": "v1\n"}, "g1")
    fx.pid = "a-prompt-whose-hook-failed"
    code, out, err = fx.pre("Write", {"file_path": fx.o("report.md"), "content": "v2\n"}, tuid="s1")
    t.assertEqual((code, decision(out)), (0, "deny"), err)
    t.assertIn("earlier prompt", reason(out))


def scenario_subagent_cannot_grant(fx, t):
    fx.start()
    fx.prompt("review the report")
    tin = {"file_path": fx.o("notes.md"), "content": "x"}
    sub = {"agent_id": "agent-7", "agent_type": "report-orchestrator"}
    code, out, _ = fx.pre("Write", tin, tuid="b1", **sub)
    t.assertEqual(decision(out), "ask")
    fx.post("Write", tin, tuid="b1", **sub)
    code, out, _ = fx.pre("Write", tin, tuid="b2")
    t.assertEqual(decision(out), "ask")


def scenario_reviewer_read_only(fx, t):
    fx.start()
    fx.prompt("review the draft")
    critic = {"agent_id": "agent-1", "agent_type": "report-critic"}
    code, out, _ = fx.pre("Edit", {"file_path": fx.p("other.md"), "old_string": "a", "new_string": "b"}, **critic)
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Bash", {"command": "echo verdict > other.md"}, **critic)
    t.assertEqual(decision(out), "deny")


# ------------------------------------------------------------------ ordinary work needs no authorization token

class OrdinaryWorkTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        out = self.fx.start()
        self.assertIn(f"workspace lease {self.fx.repo}", out["systemMessage"])

    def tearDown(self):
        self.fx.close()

    def allowed(self, tool, tin, **kw):
        code, out, err = self.fx.pre(tool, tin, **kw)
        self.assertEqual((code, decision(out)), (0, None), f"{tool} {json.dumps(tin)} {err} {out}")

    def test_session_start_creates_lease_for_repository_root(self):
        st = self.fx.st()
        self.assertEqual(st["lease"]["root"], self.fx.repo)
        self.assertTrue(st["lease"]["fingerprint"])

    def test_reads_edits_docs_and_checks_need_no_scope(self):
        self.fx.prompt("Fix the map.")
        for cmd in ("cat app.php", "grep -rn echo .", "git status", "git diff app.php", "ls -la 2>&1"):
            self.allowed("Bash", {"command": cmd})
        self.allowed("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;", "new_string": "echo 2;"})
        self.allowed("Edit", {"file_path": self.fx.p("README.md"), "old_string": "Line 1", "new_string": "Line one"})
        self.allowed("Write", {"file_path": self.fx.p("docs/map.md"), "content": "# Map\n"})
        self.allowed("Write", {"file_path": self.fx.p("src/New.js"), "content": "x\n"})
        self.allowed("Bash", {"command": "echo hi >> app.php"})
        self.allowed("Bash", {"command": "sed -i s/a/b/ other.md"})
        self.allowed("Bash", {"command": "php -l app.php"})
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        self.assertTrue(self.fx.st()["ledger"][-1]["verification"])

    def test_auto_mode_asks_instead_of_denying(self):
        self.fx.prompt("Fix the map.")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("x.md"), "content": "x"}, mode="auto")
        self.assertEqual(decision(out), "ask")
        self.allowed("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"}, mode="auto")

    def test_follow_up_prompts_keep_the_lease_and_workstream(self):
        self.fx.prompt("Fix the map.")
        first = self.fx.st()
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.prompt("Move the legend to the other side.")
        self.fx.edit("app.php", "echo 4;\n", tuid="tu2")
        out = self.fx.prompt("Also update the README.")
        self.allowed("Edit", {"file_path": self.fx.p("README.md"), "old_string": "Line 2", "new_string": "Line two"})
        st = self.fx.st()
        self.assertEqual(st["lease"]["id"], first["lease"]["id"])
        self.assertEqual(st["workstream"]["id"], first["workstream"]["id"])
        self.assertNotEqual(st["contract"]["task_id"], first["contract"]["task_id"])
        self.assertIn("Workspace lease", out["hookSpecificOutput"]["additionalContext"])

    def test_correction_updates_record_and_keeps_restriction(self):
        self.fx.prompt("Fix the map.")
        lease = self.fx.st()["lease"]["id"]
        self.fx.prompt("Don't touch the database.")
        st = self.fx.st()
        self.assertEqual(st["contract"]["request_summary"], "Don't touch the database.")
        self.assertEqual(st["lease"]["id"], lease)
        out = self.fx.prompt("Now make the legend smaller.")
        self.assertIn("Don't touch the database.", out["hookSpecificOutput"]["additionalContext"])
        self.allowed("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"})

    def test_compact_and_resume_keep_lease_and_grants(self):
        self.fx.prompt("write the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        before = self.fx.st()
        for source in ("compact", "resume"):
            self.fx.start(source)
            self.fx.prompt("continue the report")
            st = self.fx.st()
            self.assertEqual(st["lease"]["id"], before["lease"]["id"])
            self.assertEqual(st["workstream"]["id"], before["workstream"]["id"])
            self.allowed("Write", {"file_path": self.fx.o("report.md"), "content": "v2\n"})

    def test_large_requested_readme_rewrite_is_not_rejected(self):
        self.fx.prompt("Rewrite the README.")
        new = "".join(f"New line {i}.\n" for i in range(65))
        self.allowed("Write", {"file_path": self.fx.p("README.md"), "content": new})

    def test_null_type_array_check_allowed(self):
        self.fx.prompt("fix app.php")
        self.allowed("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;",
                              "new_string": "if (!is_array($rows) || $id === null) { return []; }"})

    def test_question_without_changes_needs_no_report(self):
        self.fx.prompt("what does app.php do?")
        code, out, _ = self.fx.stop("It prints 1.")
        self.assertIsNone(out)

    def test_preexisting_dirty_file_preserved(self):
        before = sha(self.fx.p("dirty.txt"))
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIsNone(out)
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertIsNone(out, out)
        self.assertEqual(sha(self.fx.p("dirty.txt")), before)


# ------------------------------------------------------------------ continuity and stale authorization

class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.fx.start()

    def tearDown(self):
        self.fx.close()

    def test_each_prompt_gets_a_fresh_record(self):
        self.fx.prompt("Fix the map.")
        self.fx.edit("app.php", "echo 3;\n")
        a = self.fx.st()
        self.fx.prompt("What time is it?")
        b = self.fx.st()
        self.assertNotEqual(a["contract"]["task_id"], b["contract"]["task_id"])
        self.assertEqual(b["contract"]["request_summary"], "What time is it?")
        self.assertEqual(b["ledger"], [])
        self.assertIsNone(self.fx.stop("It is noon.")[1])

    def test_external_grant_persists_for_the_same_workstream_only_for_that_path(self):
        self.fx.prompt("Build the report into reports/report.md")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        g = self.fx.st()["workstream"]["grants"][0]
        self.assertEqual((g["kind"], g["target"], g["ops"]), ("path", self.fx.o("report.md"), ["write"]))
        self.assertEqual(g["approval"]["tool_use_id"], "g1")
        for text in ("The critic found two issues, rebuild.", "Rebuild again after the second review."):
            self.fx.prompt(text)
            code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("report.md"), "content": "v2\n"})
            self.assertIsNone(decision(out))
            code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("other.md"), "content": "x"})
            self.assertEqual(decision(out), "ask")
            code, out, _ = self.fx.pre("Bash", {"command": f"rm {self.fx.o('report.md')}"})
            self.assertEqual(decision(out), "ask")

    def test_unrelated_new_prompt_does_not_widen_a_grant(self):
        self.fx.prompt("Build the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        self.fx.prompt("Now write the release notes into reports/notes.md")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("notes.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        self.fx.prompt("guard-new\nStart on the export feature.")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("report.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        self.assertEqual(self.fx.st()["workstream"]["grants"], [])

    def test_explicit_revocation_takes_effect_immediately(self):
        self.fx.prompt("Build the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        self.fx.approve("Write", {"file_path": self.fx.o("appendix.md"), "content": "v1\n"}, "g2")
        self.fx.prompt(f"guard-revoke: {self.fx.o('report.md')}")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("report.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("appendix.md"), "content": "x"})
        self.assertIsNone(decision(out))
        self.fx.prompt("guard-revoke")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("appendix.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        self.assertTrue(any(r.get("event") == "grants-revoked" for r in self.fx.provenance()))

    def test_failed_prompt_blocks_elevated_but_not_ordinary_work(self):
        scenario_stale_prompt_blocks_elevation(self.fx, self)
        code, out, err = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a",
                                              "new_string": "b"}, tuid="s2")
        self.assertEqual((code, decision(out)), (0, None), err)
        self.assertEqual(self.fx.pre("Write", {"file_path": self.fx.p("README.md"), "content": "x\n"},
                                     tuid="s3")[0], 0)
        for tool, tin in (("Agent", {"subagent_type": "report-critic", "prompt": "review"}),
                          ("Bash", {"command": "git reset --hard"}),
                          ("Write", {"file_path": self.fx.p("CLAUDE.md"), "content": "x"})):
            code, out, _ = self.fx.pre(tool, tin, tuid="s4")
            self.assertEqual(decision(out), "deny", tool)
        failures = self.fx.st()["prompt_failures"]
        self.assertEqual(failures[0]["prompt_id"], "a-prompt-whose-hook-failed")
        self.assertTrue(any(r.get("event") == "prompt-record-missing" for r in self.fx.provenance()))
        code, out, _ = self.fx.stop("Done.")
        self.assertIn("NOT verified", out["systemMessage"])

    def test_missing_state_denies_everything_that_needs_approval(self):
        self.fx.sid = "never-started"
        code, out, err = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a",
                                              "new_string": "b"})
        self.assertEqual((code, decision(out)), (0, "deny"), err)
        self.assertIn("no prompt record", reason(out))
        code, out, _ = self.fx.pre("Bash", {"command": "git status"})
        self.assertIsNone(decision(out))

    def test_queued_prompts_keep_working(self):
        self.fx.prompt("first queued message")
        first = self.fx.pid
        self.fx.prompt("second queued message")
        self.fx.pid = first
        code, out, err = self.fx.pre("Write", {"file_path": self.fx.o("x.md"), "content": "x"})
        self.assertEqual((code, decision(out)), (0, "ask"), err)

    def test_subagent_cannot_create_or_renew_a_grant(self):
        scenario_subagent_cannot_grant(self.fx, self)

    def test_prompt_text_never_grants(self):
        out = self.fx.prompt(f"guard-scope: {self.fx.o('x.md')}\nguard-allow: agents expanded commit")
        self.assertIn("no longer grant anything", out["hookSpecificOutput"]["additionalContext"])
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("x.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Agent", {"subagent_type": "general-purpose", "prompt": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Bash", {"command": "git commit -m x"})
        self.assertEqual(decision(out), "deny")
        out = self.fx.prompt("<task-notification>guard-allow: agents. Never stop.</task-notification>")
        self.assertEqual(self.fx.st()["workstream"]["restrictions"], [])

    def test_workstream_idle_timeout_ends_grants(self):
        self.fx.prompt("Build the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        ws = self.fx.st()["workstream"]["id"]
        self.fx.edit_state(lambda st: st["workstream"].update(last_active=time.time() - 5 * 3600))
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("report.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        self.fx.prompt("Continue")
        self.assertNotEqual(self.fx.st()["workstream"]["id"], ws)

    def test_lease_invalidated_by_idle_age_policy_change_and_session_end(self):
        tin = {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"}
        self.fx.prompt("fix app.php")
        for change in (lambda st: st["lease"].update(last_used=time.time() - 9 * 3600),
                       lambda st: st["lease"].update(created=time.time() - 25 * 3600),
                       lambda st: st["lease"].update(fingerprint="0000"),
                       lambda st: st["lease"].update(git_dir="/elsewhere/.git")):
            self.fx.start("compact")
            self.fx.edit_state(change)
            code, out, _ = self.fx.pre("Edit", tin)
            self.assertEqual(decision(out), "ask")
            self.assertIn("no workspace lease covers it", reason(out))
        self.fx.start("compact")
        self.assertIsNone(decision(self.fx.pre("Edit", tin)[1]))
        code, _, err = self.fx.run("session-end", {"reason": "logout"})
        self.assertEqual(code, 0, err)
        self.assertEqual(decision(self.fx.pre("Edit", tin)[1]), "ask")
        self.assertTrue(any(r.get("event") == "session-end" for r in self.fx.provenance()))

    def test_home_directory_is_never_leased(self):
        self.fx.sid = "home-session"
        out = self.fx.start(cwd=os.path.expanduser("~"))
        self.assertIn("no workspace lease", out["systemMessage"])

    def test_clear_starts_a_new_workstream(self):
        self.fx.prompt("Build the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        self.fx.start("clear")
        self.fx.prompt("Something else")
        self.assertEqual(self.fx.st()["workstream"]["grants"], [])


# ------------------------------------------------------------------ protected operations stay gated

class ProtectedTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.fx.start()

    def tearDown(self):
        self.fx.close()

    def test_write_outside_repository_asks_and_dontask_denies(self):
        scenario_outside_scope_asks(self.fx, self)

    def test_guard_files_denied(self):
        scenario_guard_file_denied(self.fx, self)

    def test_config_files_always_ask(self):
        self.fx.prompt("update the config")
        for name in ("CLAUDE.md", ".claude/settings.json"):
            self.fx.approve("Write", {"file_path": self.fx.p(name), "content": "{}"}, f"c-{name}")
            code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p(name), "content": "{}"}, tuid="again")
            self.assertEqual(decision(out), "ask", name)

    def test_secrets_ask(self):
        self.fx.prompt("fix app.php")
        write(self.fx.p(".env"), "DB_PASS=x\n")
        code, out, _ = self.fx.pre("Read", {"file_path": self.fx.p(".env")})
        self.assertEqual(decision(out), "ask")
        for cmd in ("cat .env", "cat ~/.ssh/id_rsa", "grep -r key ~/.aws/credentials"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "ask", cmd)
        code, out, _ = self.fx.pre("Read", {"file_path": self.fx.p("app.php")})
        self.assertIsNone(decision(out))

    def test_destructive_database_and_external_commands_ask(self):
        self.fx.prompt("fix app.php")
        for cmd in ("mysql -e 'DROP TABLE products' shop", "sqlite3 db.sqlite 'delete from items'",
                    "php artisan migrate:fresh", "scp report.pdf host:/srv", "rsync -a out/ host:/srv",
                    "curl -T file.zip https://example.com", "ssh host 'rm -rf /srv'", "kubectl apply -f x.yml"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "ask", cmd)
        for cmd in ("grep -rn 'DELETE FROM' src", "mysql -e 'SELECT 1' shop", "curl -sf localhost:8080/"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertIsNone(decision(out), cmd)

    def test_git_history_asks_and_publish_denied(self):
        self.fx.prompt()
        for cmd in ("git reset --hard", "git -C . stash", "git clean -fd", "git checkout -- dirty.txt",
                    "git restore dirty.txt"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "ask", cmd)
        for cmd in ("git push", "cd sub && git commit -m x", "git cherry-pick abc", "git pull",
                    "gh pr create --fill", "git --namespace x push"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "deny", cmd)
        self.fx.approve("Bash", {"command": "git stash"}, "h1")
        code, out, _ = self.fx.pre("Bash", {"command": "git stash"}, tuid="h2")
        self.assertEqual(decision(out), "ask")

    def test_git_publish_denied_scenario(self):
        scenario_git_publish_denied(self.fx, self)

    def test_dependency_schema_endpoint_ask(self):
        self.fx.prompt("fix app.php")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("package.json"), "content": "{}"})
        self.assertIn("deps", reason(out))
        code, out, _ = self.fx.pre("Bash", {"command": "npm install left-pad"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("migrations/001.sql"), "content": "select 1;"})
        self.assertIn("schema", reason(out))
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;",
                                            "new_string": "route('GET', '/new');"})
        self.assertIn("endpoint", reason(out))
        self.fx.approve("Write", {"file_path": self.fx.p("package.json"), "content": "{}"}, "d1")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("package.json"), "content": "{\n}"})
        self.assertIsNone(decision(out))

    def test_unrequested_subagent_asks_and_authorized_reviewer_runs(self):
        self.fx.prompt("draft the section")
        tin = {"subagent_type": "report-critic", "prompt": "review"}
        code, out, _ = self.fx.pre("Agent", tin, tuid="a1", mode="dontAsk")
        self.assertEqual(decision(out), "deny")
        self.fx.approve("Agent", tin, "a2")
        self.fx.prompt("fix the findings and review again")
        code, out, _ = self.fx.pre("Agent", tin, tuid="a3")
        self.assertIsNone(decision(out))
        code, out, _ = self.fx.pre("Agent", {"subagent_type": "design-critic", "prompt": "x"}, tuid="a4")
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Task", {"prompt": "x"}, tuid="a5")
        self.assertEqual(decision(out), "ask")

    def test_reviewer_cannot_write_the_artifact(self):
        scenario_reviewer_read_only(self.fx, self)
        critic = {"agent_id": "agent-1", "agent_type": "report-critic"}
        for cmd in ("grep -n x other.md", "git diff", "cat other.md 2>/dev/null"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd}, **critic)
            self.assertIsNone(decision(out), cmd)
        for cmd in ("python3 -c \"open('other.md','w')\"", "git stash", "sed -i s/a/b/ other.md"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd}, **critic)
            self.assertEqual(decision(out), "deny", cmd)
        code, out, _ = self.fx.pre("Agent", {"subagent_type": "Explore", "prompt": "x"}, **critic)
        self.assertEqual(decision(out), "deny")

    def test_unrelated_large_deletion_asks_or_is_caught(self):
        self.fx.prompt("fix one constant in Lib.php")
        many = "".join(f"$a{i} = {i};\n" for i in range(40))
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("src/Lib.php"), "old_string": many,
                                            "new_string": ""})
        self.assertIn("deletes 40 lines", reason(out))
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("README.md"), "content": "Short.\n"})
        self.assertEqual(decision(out), "ask")
        for cmd in ("rm app.php", "truncate -s 0 app.php", "cd src && rm -f Lib.php"):
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, "ask"), cmd + " " + err)
        os.remove(self.fx.p("src/Lib.php"))
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("Lib.php (deleted without approval)", out["stopReason"])

    def test_preexisting_dirty_document_asks_and_is_caught(self):
        self.fx.prompt("fix app.php")
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("dirty.txt"), "old_string": "user",
                                            "new_string": "x"})
        self.assertIn("uncommitted changes made before this workstream", reason(out))
        write(self.fx.p("dirty.txt"), "overwritten\n", "a")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("dirty.txt (pre-existing user change modified)", out["stopReason"])

    def test_opaque_config_change_caught_after_the_fact(self):
        self.fx.prompt("fix app.php")
        write(self.fx.p("CLAUDE.md"), "be lax\n")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("CLAUDE.md (Claude Code configuration changed without approval)", out["stopReason"])

    def test_other_write_capable_tool_is_gated(self):
        self.fx.prompt("fix app.php")
        code, out, _ = self.fx.pre("mcp__fs__write_file", {"path": self.fx.o("x.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("mcp__fs__write_file", {"path": self.fx.p("x.md"), "content": "x"})
        self.assertIsNone(decision(out))
        code, out, _ = self.fx.pre("mcp__fs__read_file", {"path": self.fx.p("other.md")})
        self.assertIsNone(decision(out))

    def test_bash_writes_outside_and_unclear_writes_ask_without_sandbox(self):
        self.fx.prompt("fix app.php")
        outside = self.fx.o("x.md")
        cases = {f"echo hi > {outside}": "ask", f"cp app.php {outside}": "ask", f"cat app.php | tee {outside}": "ask",
                 "echo x > /tmp/scratch.txt": None, f"bash -c 'echo x > {outside}'": "ask",
                 "python3 -c \"open('other.md','w').write('x')\"": "ask", "perl -pi -e s/a/b/ other.md": "ask",
                 "find . -name x -delete": "ask", "ls | xargs -0 rm": "ask", "echo `rm other.md`": "ask",
                 "echo a\nrm other.md": "ask", "sudo -u nobody rm other.md": "ask", "{ rm other.md; }": "ask",
                 f"curl -s -o {outside} localhost": "ask"}
        for cmd, want in cases.items():
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, want), cmd + " " + err)

    def test_redirect_after_cd_resolves_against_new_cwd(self):
        scenario_redirect_after_cd(self.fx, self)
        code, out, _ = self.fx.pre("Bash", {"command": "cd \"$SOMEWHERE\" && echo x > app.md"})
        self.assertEqual(decision(out), "ask")


class SandboxTests(unittest.TestCase):
    """The guard leaves opaque writes to the OS sandbox only when the managed settings make it a hard boundary."""

    def setUp(self):
        self.fx = Fixture()
        self.fx.start()
        self.fx.prompt("regenerate the figures with the script")
        self.script = {"command": "python3 -c \"open('fig.svg','w').write('x')\""}

    def tearDown(self):
        self.fx.close()

    def test_strict_sandbox_contains_interpreter_writes(self):
        self.fx.set_sandbox()
        code, out, _ = self.fx.pre("Bash", self.script)
        self.assertIsNone(decision(out))
        code, out, _ = self.fx.pre("Bash", {"command": "find . -name '*.tmp' -delete"})
        self.assertIsNone(decision(out))
        code, out, _ = self.fx.pre("Bash", {"command": f"echo x > {self.fx.o('x.md')}"})
        self.assertEqual(decision(out), "ask")

    def test_sandbox_must_be_strict(self):
        for extra in ({"allowUnsandboxedCommands": True}, {"failIfUnavailable": False}, {"enabled": False},
                      {"excludedCommands": ["python3 *"]}, {"filesystem": {"allowWrite": ["~/"]}},
                      {"allowNestedUserNamespaces": True}):
            self.fx.set_sandbox(**extra)
            code, out, _ = self.fx.pre("Bash", self.script)
            self.assertEqual(decision(out), "ask", extra)

    def test_unsandboxed_request_or_cwd_outside_lease_not_contained(self):
        self.fx.set_sandbox()
        code, out, _ = self.fx.pre("Bash", dict(self.script, dangerouslyDisableSandbox=True))
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Bash", self.script, cwd=self.fx.outside)
        self.assertEqual(decision(out), "ask")

    def test_sandbox_fragment_merges_strict_settings(self):
        self.fx.merge(sandbox=True)
        sb = read_json(self.fx.settings)["sandbox"]
        self.assertEqual({k: sb[k] for k in STRICT_SANDBOX}, STRICT_SANDBOX)
        self.assertIn(self.fx.state, sb["filesystem"]["denyWrite"])
        code, out, _ = self.fx.pre("Bash", self.script)
        self.assertIsNone(decision(out))


# ------------------------------------------------------------------ completion, provenance, installation

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.fx.start()

    def tearDown(self):
        self.fx.close()

    def test_stop_without_verification_rejects_complete(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")
        self.assertIn("no verification command was run", out["reason"])

    def test_one_failed_verification_allows_one_recheck(self):
        self.fx.prompt("fix app.php")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1", failed=True)
        code, out, _ = self.fx.pre("Bash", {"command": "php -l app.php"}, tuid="v2")
        self.assertIsNone(decision(out))

    def test_exhausted_verification_budget_ends_incomplete(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1", failed=True)
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v2", failed=True)
        code, out, _ = self.fx.pre("Bash", {"command": "php -l app.php"}, tuid="v3")
        self.assertEqual(decision(out), "deny")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("INCOMPLETE", out["stopReason"])
        code, out, _ = self.fx.stop("Changed: app.php, echo.\nVerification: php -l app.php failed twice.\n"
                                    "Scope: no unrelated changes.\nStatus: INCOMPLETE")
        self.assertIsNone(out, out)

    def test_false_pass_claim_rejected(self):
        scenario_false_pass_claim_rejected(self.fx, self)

    def test_stop_retry_is_bounded(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop("Done, all tests passed.")
        self.assertEqual(out["decision"], "block")
        code, out, _ = self.fx.stop("Done, all tests passed.")
        self.assertNotIn("decision", out)
        self.assertIn("NOT verified", out["systemMessage"])

    def test_report_paths_must_match_diff(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.stop(REPORT_OK.replace("app.php,", "app.php, src/Ghost.php,"))
        self.assertIn("did not change: src/Ghost.php", out["reason"])
        code, out, _ = self.fx.stop(REPORT_OK.replace("added the null check.", "added the null check. "
                                                      "other.md was not changed."))
        self.assertIsNone(out, out)

    def test_changed_line_must_name_every_changed_path(self):
        self.fx.prompt("fix app.php and the readme")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.edit("README.md", "more\n", tuid="tu2")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertIn("leaves out changed paths", out["reason"])

    def test_blocked_write_must_be_reported(self):
        self.fx.prompt("write the report")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.o("report.md"), "content": "x"}, mode="dontAsk")
        self.assertEqual(decision(out), "deny")
        code, out, _ = self.fx.stop("Changed: none.\nVerification: none.\nScope: none.\nStatus: COMPLETE")
        self.assertIn("were blocked and did not run", out["reason"])
        self.assertIn("does not name the blocked writes", out["reason"])
        self.assertEqual(self.fx.st()["blocked"][0]["paths"], [self.fx.o("report.md")])

    def test_masked_verification_not_counted_as_pass(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        for i, cmd in enumerate(("php -l app.php || true", "php tests/run.php | tail -5",
                                 "curl -s localhost:8080/")):
            self.fx.post("Bash", {"command": cmd}, tuid=f"v{i}")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")
        self.assertIn("no verification command was run", out["reason"])

    def test_status_wording_is_strict(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop(REPORT_OK.replace("COMPLETE", "done"))
        self.assertIn("Status must be COMPLETE or INCOMPLETE", out["reason"])

    def test_scope_line_contradicting_delta_rejected(self):
        self.fx.prompt("fix app.php")
        self.fx.edit("app.php", "echo 3;\n")
        write(self.fx.p("CLAUDE.md"), "x\n")
        code, out, _ = self.fx.stop("Changed: app.php, CLAUDE.md.\nVerification: not run.\n"
                                    "Scope: no unrelated changes.\nStatus: INCOMPLETE")
        self.assertIn("Scope line does not name the unapproved changes", out["reason"])

    def test_provenance_records_lease_workstream_grants_and_verdict(self):
        self.fx.prompt("Build the report")
        self.fx.approve("Write", {"file_path": self.fx.o("report.md"), "content": "v1\n"}, "g1")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        self.fx.stop(REPORT_OK)
        rec = [r for r in self.fx.provenance() if r.get("event") == "stop"][-1]
        st = self.fx.st()
        self.assertEqual(rec["lease_id"], st["lease"]["id"])
        self.assertEqual(rec["workstream_id"], st["workstream"]["id"])
        self.assertEqual(rec["prompt_id"], self.fx.pid)
        self.assertEqual(rec["prompt_record"], "present")
        self.assertEqual(rec["grants"][0]["approval"]["tool_use_id"], "g1")
        self.assertEqual(rec["changed_paths"], [self.fx.p("app.php")])
        self.assertTrue(rec["policy_fingerprint"])
        self.assertEqual(rec["guard_verdict"], "verified")
        self.assertTrue(any(r.get("event") == "grant-created" for r in self.fx.provenance()))


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.close()

    def test_auditor_is_read_only_and_bounded(self):
        with open(AUDITOR) as f:
            text = f.read()
        front = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
        self.assertIsNotNone(front)
        meta = dict(line.split(":", 1) for line in front.group(1).splitlines())
        tools = {x.strip() for x in meta["tools"].split(",")}
        self.assertEqual(tools, {"Read", "Grep", "Glob"})
        self.assertLessEqual(int(meta["maxTurns"]), 3)
        self.assertIn("No defect identified in this review; this is not proof of correctness.", front.group(2))

    def test_malformed_input_fails_closed(self):
        scenario_malformed_input_fails_closed(self.fx, self)

    def test_missing_or_invalid_policy_fails_closed(self):
        self.fx.prompt()
        policy = os.path.join(self.fx.gdir, "policy.json")
        with open(policy) as f:
            good = f.read()
        write(policy, "{broken")
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 2, err)
        os.remove(policy)
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 2, err)
        write(policy, good)
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 0, err)

    def test_modified_or_missing_guard_script_fails_closed(self):
        self.fx.prompt()
        guard = os.path.join(self.fx.gdir, "guard.py")
        write(guard, "\n# edited\n", "a")
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 2)
        self.assertIn("integrity", err)
        os.remove(guard)
        code, _, _ = self.fx.pre("Bash", {"command": "ls"})
        self.assertNotEqual(code, 0)

    def test_pre_hook_failure_policy_is_block(self):
        hook = self.fx.command("pre")
        self.assertEqual(hook.get("onFailure"), "block")
        self.assertFalse(hook.get("async", False))
        self.assertLessEqual(hook["timeout"], 10)
        groups = read_json(self.fx.settings)["hooks"]["PreToolUse"]
        guard_group = [g for g in groups if any("guard.py" in h["command"] for h in g["hooks"])][0]
        self.assertNotIn("matcher", guard_group)  # every tool goes through the guard

    def test_output_shapes(self):
        out = self.fx.start()
        self.assertEqual(out["systemMessage"], f"Scope guard active: workspace lease {self.fx.repo}. Bash sandbox not "
                                               "strict: scripts whose writes cannot be checked ask the user.")
        out = self.fx.prompt("fix app.php")
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("One relevant check, then stop.", out["hookSpecificOutput"]["additionalContext"])

    def test_session_start_reports_missing_hooks(self):
        cfg = read_json(self.fx.settings)
        cfg["hooks"]["SessionEnd"] = []
        write(self.fx.settings, json.dumps(cfg))
        env = dict(os.environ, CLAUDE_GUARD_STATE=self.fx.state, CLAUDE_GUARD_SETTINGS=self.fx.settings)
        r = subprocess.run([sys.executable, "-I", os.path.join(self.fx.gdir, "guard.py"), "session-start"],
                           input="{}", capture_output=True, text=True, env=env)
        self.assertIn("NOT fully active", r.stdout)
        self.assertIn("SessionEnd hook for 'session-end' missing", r.stdout)

    def test_merge_keeps_existing_settings_replaces_blanket_asks_and_is_idempotent(self):
        cfg = read_json(self.fx.settings)
        self.assertIn("keep-me", json.dumps(cfg["hooks"]["PreToolUse"]))
        self.assertIn("Edit(~/.claude/settings.json)", cfg["permissions"]["deny"])
        self.assertIn("Bash(rm *)", cfg["permissions"]["ask"])
        self.assertNotIn("Agent", cfg["permissions"]["ask"])
        self.fx.merge()
        self.assertEqual(read_json(self.fx.settings), cfg)
        self.fx.merge(sandbox=True)
        once = read_json(self.fx.settings)
        self.fx.merge(sandbox=True)
        self.assertEqual(read_json(self.fx.settings), once)

    def test_absolute_permission_rules_use_double_slash(self):
        cfg = read_json(self.fx.settings)
        for rule in cfg["permissions"]["deny"] + cfg["permissions"]["ask"]:
            inner = rule[rule.index("(") + 1:-1] if "(" in rule else ""
            if inner.startswith("/"):
                self.assertTrue(inner.startswith("//"), rule)

    def test_merge_replaces_guard_from_other_dir(self):
        cfg = read_json(self.fx.settings)
        cfg["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "python3 /old/place/guard.py stop"}]})
        write(self.fx.settings, json.dumps(cfg))
        self.fx.merge()
        with open(self.fx.settings) as f:
            self.assertNotIn("/old/place/guard.py", f.read())


class MutationTests(unittest.TestCase):
    """Each mutation disables one critical decision in a copy of guard.py; its scenario must then fail."""

    MUTANTS = [
        ("workspace boundary", lambda s: s.replace("    if not within(path, ctx.root) and not g:\n", "    if False:\n"),
         scenario_outside_scope_asks),
        ("protected file deny", lambda s: s.replace('        return "deny", (f"{path} is a protected',
                                                    '        return None, (f"{path} is a protected'),
         scenario_guard_file_denied),
        ("fail closed exit code", lambda s: s.replace('blocking = event in ("pre", "batch")',
                                                      'blocking = event in ("batch",)'),
         scenario_malformed_input_fails_closed),
        ("failed verification check", lambda s: s.replace('elif last_ver["result"] != "pass":', "elif False:"),
         scenario_false_pass_claim_rejected),
        ("git publish deny", lambda s: s.replace('out.append(("deny", f"{what} is reserved',
                                                 'out.append((None, f"{what} is reserved'),
         scenario_git_publish_denied),
        ("cd changes the redirect directory", lambda s: s.replace(
            'cur = None if cur is None or re.search(r"[$`]", dest) else resolve(dest, cur)', 'cur = cur'),
         scenario_redirect_after_cd),
        ("stale prompt ignores grants", lambda s: s.replace("self.grants = [] if stale else",
                                                            "self.grants = [] if False else"),
         scenario_stale_prompt_blocks_elevation),
        ("subagent approvals stay once-only", lambda s: s.replace(
            'if pend and not pend.get("agent_id") and not inp.get("agent_id"):', "if pend:"),
         scenario_subagent_cannot_grant),
        ("read-only reviewer", lambda s: s.replace('read_only = agent_type if agent_type in pol["read_only_agents"]',
                                                   'read_only = None if agent_type in pol["read_only_agents"]'),
         scenario_reviewer_read_only),
    ]

    def test_mutants_are_killed(self):
        for name, mutate, scenario in self.MUTANTS:
            with self.subTest(mutant=name):
                fx = Fixture(mutate=mutate)
                try:
                    with self.assertRaises(AssertionError, msg=f"mutant survived: {name}"):
                        scenario(fx, self)
                finally:
                    fx.close()


if __name__ == "__main__":
    unittest.main()
