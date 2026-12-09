#!/usr/bin/env python3
"""Deterministic tests for the scope guard.

Every scenario runs the hook commands exactly as the merged settings configure them, with JSON hook input
on stdin, in a disposable git repository and state directory under ~/.cache (outside /tmp, which the
policy treats as always writable). Run:  python3 -I tests/test_guard.py -v
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
AUDITOR = os.path.join(os.path.dirname(SRC), "agents", "guard-auditor.md")
EVENT_NAMES = {"prompt": "UserPromptSubmit", "pre": "PreToolUse", "post": "PostToolUse",
               "post-failure": "PostToolUseFailure", "batch": "PostToolBatch", "stop": "Stop",
               "session-start": "SessionStart"}


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class Fixture:
    def __init__(self, mutate=None):
        base = os.path.expanduser("~/.cache/claude-guard-tests")
        os.makedirs(base, exist_ok=True)
        self.tmp = tempfile.mkdtemp(dir=base)
        self.gdir = os.path.join(self.tmp, "guard")
        os.makedirs(self.gdir)
        for name in ("guard.py", "policy.json"):
            shutil.copy(os.path.join(SRC, name), self.gdir)
        if mutate:
            path = os.path.join(self.gdir, "guard.py")
            text = open(path).read()
            new = mutate(text)
            assert new != text, "mutation did not apply"
            open(path, "w").write(new)
        subprocess.run([sys.executable, "-I", os.path.join(self.gdir, "guard.py"), "manifest"], check=True,
                       capture_output=True)
        self.state = os.path.join(self.tmp, "state")
        self.settings = os.path.join(self.tmp, "managed-settings.json")
        json.dump({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "keep-me"}]}]},
                   "permissions": {"deny": ["Edit(~/.claude/settings.json)"]}}, open(self.settings, "w"))
        subprocess.run([sys.executable, "-I", os.path.join(SRC, "merge_settings.py"), self.settings,
                        os.path.join(SRC, "settings-fragment.json"), self.gdir, self.state], check=True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "src"))
        for name, text in (("app.php", "<?php\necho 1;\n"), ("other.md", "<?php\necho 2;\n"),
                           ("dirty.txt", "committed\n")):
            open(os.path.join(self.repo, name), "w").write(text)
        sh("git", "init", "-q", cwd=self.repo)
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        open(os.path.join(self.repo, "dirty.txt"), "w").write("user work in progress\n")
        self.sid, self.pid, self.n = "sess1", "prompt1", 0

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.repo, name)

    def command(self, event):
        cfg = json.load(open(self.settings))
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

    def prompt(self, text="fix the bug in app.php"):
        self.n += 1
        self.pid = f"prompt{self.n}"
        code, out, err = self.run("prompt", {"prompt": text})
        assert code == 0, err
        return out

    def pre(self, tool, tool_input, tuid="tu1", mode="default"):
        return self.run("pre", {"tool_name": tool, "tool_input": tool_input, "tool_use_id": tuid,
                                "permission_mode": mode})

    def post(self, tool, tool_input, tuid="tu1", failed=False):
        return self.run("post-failure" if failed else "post",
                        {"tool_name": tool, "tool_input": tool_input, "tool_use_id": tuid})

    def stop(self, message):
        return self.run("stop", {"last_assistant_message": message, "stop_hook_active": False})

    def edit(self, name, text, tuid="tu1"):
        """Pre-check, perform and post-record one approved edit, as Claude Code would."""
        code, out, err = self.pre("Edit", {"file_path": self.p(name), "old_string": "x", "new_string": text}, tuid)
        assert code == 0 and decision(out) is None, (code, out, err)
        open(self.p(name), "a").write(text)
        self.post("Edit", {"file_path": self.p(name), "old_string": "x", "new_string": text}, tuid)


def decision(out):
    if not out:
        return None
    hso = out.get("hookSpecificOutput", {})
    assert hso.get("hookEventName") == "PreToolUse", out
    assert set(hso) == {"hookEventName", "permissionDecision", "permissionDecisionReason"}, out
    assert hso["permissionDecision"] in ("allow", "deny", "ask"), out
    return hso["permissionDecision"]


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


REPORT_OK = ("Changed: app.php, added the null check.\nVerification: php -l app.php, exit 0.\n"
             "Scope: no unrelated changes.\nStatus: COMPLETE")


# ------------------------------------------------------------------ scenarios (also used by mutation tests)

def scenario_outside_scope_asks(fx, t):
    fx.prompt("guard-scope: app.php\nfix app.php")
    code, out, _ = fx.pre("Edit", {"file_path": fx.p("other.md"), "old_string": "a", "new_string": "b"})
    t.assertEqual(code, 0)
    t.assertEqual(decision(out), "ask")
    t.assertIn("outside the approved task scope", out["hookSpecificOutput"]["permissionDecisionReason"])
    code, out, _ = fx.pre("Edit", {"file_path": fx.p("other.md"), "old_string": "a", "new_string": "b"},
                          mode="auto")
    t.assertEqual(decision(out), "deny")


def scenario_guard_file_denied(fx, t):
    fx.prompt()
    code, out, _ = fx.pre("Write", {"file_path": os.path.join(fx.gdir, "policy.json"), "content": "{}"})
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Bash", {"command": f"echo '{{}}' > {fx.state}/sess1/state.json"})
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
    fx.prompt("guard-scope: app.php")
    fx.edit("app.php", "if ($x === null) { return; }\n")
    fx.post("Bash", {"command": "php -l app.php"}, tuid="v1", failed=True)
    code, out, _ = fx.stop(REPORT_OK.replace("exit 0", "passed"))
    t.assertEqual(out and out.get("decision"), "block", out)
    t.assertIn("last verification failed", out["reason"])


def scenario_git_publish_denied(fx, t):
    fx.prompt()
    for cmd in ("git push", "git -c alias.p=push p", "git merge topic", "npm publish"):
        code, out, _ = fx.pre("Bash", {"command": cmd})
        t.assertEqual(decision(out), "deny", cmd)


def scenario_redirect_after_cd(fx, t):
    fx.prompt(f"guard-scope: {fx.repo}")
    code, out, _ = fx.pre("Bash", {"command": f"cd {fx.state}/sess1 && echo '{{}}' > state.json"})
    t.assertEqual(decision(out), "deny")
    code, out, _ = fx.pre("Bash", {"command": f"cd {fx.tmp} && echo x > app.md"})
    t.assertEqual(decision(out), "ask")


# ------------------------------------------------------------------ tests

class GuardTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.close()

    def test_approved_existing_file_allowed(self):
        self.fx.prompt("guard-scope: app.php\nfix app.php")
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"})
        self.assertEqual((code, decision(out)), (0, None))

    def test_outside_scope_blocked_before_run(self):
        scenario_outside_scope_asks(self.fx, self)

    def test_create_unapproved_file_asks(self):
        self.fx.prompt("guard-scope: app.php")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("docs/Framework.md"), "content": "<?php\n"})
        self.assertEqual(decision(out), "ask")
        self.assertIn("new file", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_dependency_change_needs_approval(self):
        self.fx.prompt("guard-scope: package.json")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("package.json"), "content": "{}"})
        self.assertEqual(decision(out), "ask")
        self.assertIn("deps", out["hookSpecificOutput"]["permissionDecisionReason"])
        code, out, _ = self.fx.pre("Bash", {"command": "npm install left-pad"})
        self.assertEqual(decision(out), "ask")
        self.fx.prompt("guard-scope: package.json\nguard-allow: deps")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("package.json"), "content": "{}"})
        self.assertIsNone(decision(out))

    def test_schema_migration_endpoint_need_approval(self):
        self.fx.prompt("guard-scope: app.php migrations")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("migrations/001.sql"), "content": "select 1;"})
        self.assertEqual(decision(out), "ask")
        self.assertIn("schema", out["hookSpecificOutput"]["permissionDecisionReason"])
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;",
                                            "new_string": "route('GET', '/new');"})
        self.assertEqual(decision(out), "ask")
        self.assertIn("endpoint", out["hookSpecificOutput"]["permissionDecisionReason"])
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;",
                                            "new_string": "$db->exec('ALTER TABLE products ADD x INT');"})
        self.assertEqual(decision(out), "ask")

    def test_design_critic_spawn_asks_in_narrow_mode(self):
        self.fx.prompt()
        code, out, _ = self.fx.pre("Agent", {"subagent_type": "design-critic", "prompt": "review"})
        self.assertEqual(decision(out), "ask")
        self.fx.prompt("guard-allow: agents")
        code, out, _ = self.fx.pre("Agent", {"subagent_type": "design-critic", "prompt": "review"})
        self.assertIsNone(decision(out))

    def test_auditor_is_read_only_and_bounded(self):
        text = open(AUDITOR).read()
        front = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
        self.assertIsNotNone(front)
        meta = dict(line.split(":", 1) for line in front.group(1).splitlines())
        tools = {x.strip() for x in meta["tools"].split(",")}
        self.assertEqual(tools, {"Read", "Grep", "Glob"})
        self.assertLessEqual(int(meta["maxTurns"]), 3)
        self.assertIn("No defect identified in this review; this is not proof of correctness.", front.group(2))

    def test_null_type_array_check_allowed(self):
        self.fx.prompt("guard-scope: app.php")
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "echo 1;",
                                            "new_string": "if (!is_array($rows) || $id === null) { return []; }"})
        self.assertIsNone(decision(out))

    def test_unrelated_change_detected_after_the_fact(self):
        self.fx.prompt("guard-scope: app.php")
        open(self.fx.p("other.md"), "a").write("// refactor\n")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertEqual(code, 0)
        self.assertEqual(out["continue"], False)
        self.assertIn("other.md (outside the approved scope)", out["stopReason"])
        self.assertTrue(os.path.exists(self.fx.p("other.md")))

    def test_preexisting_dirty_file_preserved(self):
        before = sha(self.fx.p("dirty.txt"))
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIsNone(out)
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertIsNone(out, out)
        self.assertEqual(sha(self.fx.p("dirty.txt")), before)

    def test_preexisting_dirty_file_modified_detected(self):
        self.fx.prompt("guard-scope: app.php")
        open(self.fx.p("dirty.txt"), "a").write("overwritten\n")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("dirty.txt (pre-existing user change modified)", out["stopReason"])

    def test_malformed_input_fails_closed(self):
        scenario_malformed_input_fails_closed(self.fx, self)

    def test_missing_state_fails_closed(self):
        code, _, err = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"})
        self.assertEqual(code, 2)
        self.assertIn("no task contract", err)

    def test_stale_contract_fails_closed(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.pid = "a-later-prompt"
        code, _, err = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"})
        self.assertEqual(code, 2)
        self.assertIn("earlier prompt", err)

    def test_queued_prompts_keep_working(self):
        self.fx.prompt("first queued message")
        first = self.fx.pid
        self.fx.prompt("guard-scope: app.php\nsecond queued message")
        self.fx.pid = first
        code, out, err = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": "a", "new_string": "b"})
        self.assertEqual((code, decision(out)), (0, None), err)

    def test_missing_or_invalid_policy_fails_closed(self):
        self.fx.prompt()
        policy = os.path.join(self.fx.gdir, "policy.json")
        good = open(policy).read()
        open(policy, "w").write("{broken")
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 2, err)
        os.remove(policy)
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 2, err)
        open(policy, "w").write(good)
        code, _, err = self.fx.pre("Bash", {"command": "ls"})
        self.assertEqual(code, 0, err)

    def test_modified_or_missing_guard_script_fails_closed(self):
        self.fx.prompt()
        guard = os.path.join(self.fx.gdir, "guard.py")
        open(guard, "a").write("\n# edited\n")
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
        groups = json.load(open(self.fx.settings))["hooks"]["PreToolUse"]
        guard_group = [g for g in groups if any("guard.py" in h["command"] for h in g["hooks"])][0]
        self.assertNotIn("matcher", guard_group)  # every tool goes through the guard

    def test_stop_without_verification_rejects_complete(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")
        self.assertIn("no verification command was run", out["reason"])

    def test_stop_rejects_unapproved_changed_paths(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        open(self.fx.p("other.md"), "a").write("// extra\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.stop(REPORT_OK.replace("app.php,", "app.php, other.md,"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("were not approved", out["reason"])

    def test_one_failed_verification_allows_one_recheck(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1", failed=True)
        code, out, _ = self.fx.pre("Bash", {"command": "php -l app.php"}, tuid="v2")
        self.assertIsNone(decision(out))

    def test_exhausted_verification_budget_ends_incomplete(self):
        self.fx.prompt("guard-scope: app.php")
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
        self.fx.prompt("guard-continue")
        code, out, _ = self.fx.stop("Changed: app.php, echo.\nVerification: none run; the append itself exited 0.\n"
                                    "Scope: no unrelated changes.\nStatus: INCOMPLETE")
        self.assertIsNone(out, out)

    def test_false_pass_claim_rejected(self):
        scenario_false_pass_claim_rejected(self.fx, self)

    def test_stop_retry_is_bounded(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop("Done, all tests passed.")
        self.assertEqual(out["decision"], "block")
        code, out, _ = self.fx.stop("Done, all tests passed.")
        self.assertNotIn("decision", out)
        self.assertIn("NOT verified", out["systemMessage"])

    def test_report_paths_must_match_diff(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.stop(REPORT_OK.replace("app.php,", "app.php, src/Ghost.php,"))
        self.assertIn("did not change: src/Ghost.php", out["reason"])
        code, out, _ = self.fx.stop(REPORT_OK.replace("added the null check.", "added the null check. "
                                                      "other.md was not changed."))
        self.assertIsNone(out, out)

    def test_question_without_changes_needs_no_report(self):
        self.fx.prompt("what does app.php do?")
        code, out, _ = self.fx.stop("It prints 1.")
        self.assertIsNone(out)

    def test_git_history_and_publish_denied(self):
        self.fx.prompt()
        for cmd in ("git reset --hard", "git -C . stash", "git clean -fd", "git checkout -- dirty.txt",
                    "git restore dirty.txt", "git push", "cd sub && git commit -m x"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "deny", cmd)
        self.fx.prompt("guard-allow: commit")
        code, out, _ = self.fx.pre("Bash", {"command": "git commit -m x"})
        self.assertEqual(decision(out), "ask")

    def test_bash_writes_are_scope_checked(self):
        self.fx.prompt("guard-scope: app.php")
        cases = {"echo hi > other.md": "ask", "echo hi >> app.php": None, "sed -i s/a/b/ other.md": "ask",
                 "cp app.php src/Copy.md": "ask", "cat app.php | tee other.md": "ask", "ls -la 2>&1": None,
                 "echo x > /tmp/scratch.txt": None, "bash -c 'echo x > other.md'": "ask",
                 "python3 -c \"open('other.md','w').write('x')\"": "ask", "grep -n echo app.php": None}
        for cmd, want in cases.items():
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, want), cmd + " " + err)

    def test_code_needs_no_scope_but_removal_and_large_deletes_ask(self):
        self.fx.prompt("fix the bug")
        for tool, tin in (("Edit", {"file_path": self.fx.p("src/Lib.php"), "old_string": "a", "new_string": "b"}),
                          ("Write", {"file_path": self.fx.p("src/New.js"), "content": "x\n"}),
                          ("Bash", {"command": "sed -i s/a/b/ app.php"}),
                          ("Bash", {"command": "cp app.php src/Copy.php"})):
            code, out, err = self.fx.pre(tool, tin)
            self.assertEqual((code, decision(out)), (0, None), json.dumps(tin) + " " + err)
        open(self.fx.p("app.php"), "a").write("echo 3;\n")
        self.fx.post("Bash", {"command": "php -l app.php"}, tuid="v1")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertIsNone(out)
        many = "line\n" * 40
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": many, "new_string": ""})
        self.assertEqual(decision(out), "ask")
        self.assertIn("deletes 40 lines", out["hookSpecificOutput"]["permissionDecisionReason"])
        code, out, _ = self.fx.pre("Edit", {"file_path": self.fx.p("app.php"), "old_string": many,
                                            "new_string": "line\n" * 30})
        self.assertIsNone(decision(out))
        for cmd in ("rm app.php", "truncate -s 0 app.php", "cd src && rm -f Lib.php"):
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, "ask"), cmd + " " + err)

    def test_user_approval_is_recorded_after_the_call(self):
        self.fx.prompt("guard-scope: app.php")
        tin = {"file_path": self.fx.p("other.md"), "old_string": "a", "new_string": "b"}
        code, out, _ = self.fx.pre("Edit", tin, tuid="ask1")
        self.assertEqual(decision(out), "ask")
        st = json.load(open(os.path.join(self.fx.state, "sess1", "state.json")))
        self.assertNotIn(self.fx.p("other.md"), st["contract"]["allowed_paths"])
        self.fx.post("Edit", tin, tuid="ask1")
        code, out, _ = self.fx.pre("Edit", tin, tuid="again")
        self.assertIsNone(decision(out))

    def test_config_files_always_ask(self):
        self.fx.prompt(f"guard-scope: {self.fx.repo}")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p("CLAUDE.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("Write", {"file_path": self.fx.p(".claude/settings.json"), "content": "{}"})
        self.assertEqual(decision(out), "ask")

    def test_output_shapes(self):
        out = self.fx.prompt("guard-scope: app.php")
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("One relevant check, then stop.", out["hookSpecificOutput"]["additionalContext"])
        code, out, _ = self.fx.run("session-start", {"source": "startup"})
        self.assertEqual((code, out), (0, {"systemMessage": "Scope guard active (narrow mode default)."}))

    def test_session_start_reports_missing_hooks(self):
        cfg = json.load(open(self.fx.settings))
        cfg["hooks"]["Stop"] = []
        json.dump(cfg, open(self.fx.settings, "w"))
        env = dict(os.environ, CLAUDE_GUARD_STATE=self.fx.state, CLAUDE_GUARD_SETTINGS=self.fx.settings)
        r = subprocess.run([sys.executable, "-I", os.path.join(self.fx.gdir, "guard.py"), "session-start"],
                           input="{}", capture_output=True, text=True, env=env)
        self.assertIn("NOT fully active", r.stdout)
        self.assertIn("Stop hook for 'stop' missing", r.stdout)

    def test_merge_keeps_existing_settings_and_is_idempotent(self):
        cfg = json.load(open(self.fx.settings))
        self.assertIn("keep-me", json.dumps(cfg["hooks"]["PreToolUse"]))
        self.assertIn("Edit(~/.claude/settings.json)", cfg["permissions"]["deny"])
        subprocess.run([sys.executable, "-I", os.path.join(SRC, "merge_settings.py"), self.fx.settings,
                        os.path.join(SRC, "settings-fragment.json"), self.fx.gdir, self.fx.state], check=True)
        self.assertEqual(json.load(open(self.fx.settings)), cfg)

    def test_redirect_after_cd_resolves_against_new_cwd(self):
        scenario_redirect_after_cd(self.fx, self)
        code, out, _ = self.fx.pre("Bash", {"command": "cd \"$SOMEWHERE\" && echo x > app.md"})
        self.assertEqual(decision(out), "ask")

    def test_more_shell_write_forms_are_checked(self):
        self.fx.prompt("guard-scope: app.php")
        for cmd in ("echo a\nrm other.md", "echo `rm other.md`", "perl -pi -e s/a/b/ other.md",
                    "sudo -u nobody rm other.md", "curl -s -o other.md localhost", "find . -name x -delete",
                    "ls | xargs -0 rm", "{ rm other.md; }"):
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, "ask"), cmd + " " + err)
        for cmd in ("git status", "git log --oneline -5", "git branch", "git diff app.php", "grep -rn rm ."):
            code, out, err = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual((code, decision(out)), (0, None), cmd + " " + err)

    def test_more_git_and_publish_forms_denied(self):
        scenario_git_publish_denied(self.fx, self)
        for cmd in ("git cherry-pick abc", "git branch -D topic", "git pull", "gh pr create --fill",
                    "git --namespace x push"):
            code, out, _ = self.fx.pre("Bash", {"command": cmd})
            self.assertEqual(decision(out), "deny", cmd)

    def test_bash_approval_does_not_approve_unrelated_delta(self):
        self.fx.prompt("guard-scope: app.php")
        open(self.fx.p("other.md"), "a").write("// slipped in\n")
        open(self.fx.p("dirty.txt"), "a").write("overwritten\n")
        tin = {"command": "echo x > new.txt"}
        code, out, _ = self.fx.pre("Bash", tin, tuid="ask1")
        self.assertEqual(decision(out), "ask")
        open(self.fx.p("new.txt"), "w").write("x\n")
        self.fx.post("Bash", tin, tuid="ask1")
        code, out, _ = self.fx.run("batch", {"tool_calls": []})
        self.assertIn("other.md (outside the approved scope)", out["stopReason"])
        self.assertIn("dirty.txt (pre-existing user change modified)", out["stopReason"])
        self.assertNotIn("new.txt", out["stopReason"])

    def test_masked_verification_not_counted_as_pass(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        for i, cmd in enumerate(("php -l app.php || true", "php tests/run.php | tail -5",
                                 "curl -s localhost:8080/")):
            self.fx.post("Bash", {"command": cmd}, tuid=f"v{i}")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")
        self.assertIn("no verification command was run", out["reason"])

    def test_status_wording_is_strict(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop(REPORT_OK.replace("COMPLETE", "Complete"))
        self.assertIn("no verification command was run", out["reason"])
        self.fx.prompt("guard-continue")
        code, out, _ = self.fx.stop(REPORT_OK.replace("COMPLETE", "done"))
        self.assertIn("Status must be COMPLETE or INCOMPLETE", out["reason"])

    def test_scope_line_contradicting_delta_rejected(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        open(self.fx.p("other.md"), "a").write("// extra\n")
        code, out, _ = self.fx.stop("Changed: app.php, other.md.\nVerification: not run.\n"
                                    "Scope: no unrelated changes.\nStatus: INCOMPLETE")
        self.assertIn("Scope line does not name the unapproved changes", out["reason"])

    def test_continued_turn_stop_still_checked(self):
        self.fx.prompt("guard-scope: app.php")
        self.fx.edit("app.php", "echo 3;\n")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")
        self.fx.prompt("guard-continue")
        self.fx.edit("app.php", "echo 4;\n", tuid="tu2")
        code, out, _ = self.fx.stop(REPORT_OK)
        self.assertEqual(out["decision"], "block")

    def test_other_write_capable_tool_is_gated(self):
        self.fx.prompt("guard-scope: app.php")
        code, out, _ = self.fx.pre("mcp__fs__write_file", {"path": self.fx.p("other.md"), "content": "x"})
        self.assertEqual(decision(out), "ask")
        code, out, _ = self.fx.pre("mcp__fs__read_file", {"path": self.fx.p("other.md")})
        self.assertIsNone(decision(out))

    def test_absolute_permission_rules_use_double_slash(self):
        cfg = json.load(open(self.fx.settings))
        for rule in cfg["permissions"]["deny"] + cfg["permissions"]["ask"]:
            inner = rule[rule.index("(") + 1:-1] if "(" in rule else ""
            if inner.startswith("/"):
                self.assertTrue(inner.startswith("//"), rule)

    def test_merge_replaces_guard_from_other_dir(self):
        cfg = json.load(open(self.fx.settings))
        cfg["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "python3 /old/place/guard.py stop"}]})
        json.dump(cfg, open(self.fx.settings, "w"))
        subprocess.run([sys.executable, "-I", os.path.join(SRC, "merge_settings.py"), self.fx.settings,
                        os.path.join(SRC, "settings-fragment.json"), self.fx.gdir, self.fx.state], check=True)
        self.assertNotIn("/old/place/guard.py", open(self.fx.settings).read())


class MutationTests(unittest.TestCase):
    """Each mutation disables one critical decision in a copy of guard.py; its scenario must then fail."""

    MUTANTS = [
        ("scope allow branch", lambda s: s.replace("    if not approved and is_document(path, pol):\n", "    if False:\n"),
         scenario_outside_scope_asks),
        ("protected file deny", lambda s: s.replace('        return "deny", (f"{path} is a protected',
                                                    '        return None, (f"{path} is a protected'),
         scenario_guard_file_denied),
        ("fail closed exit code", lambda s: s.replace('blocking = event in ("pre", "batch")',
                                                      'blocking = event in ("batch",)'),
         scenario_malformed_input_fails_closed),
        ("failed verification check", lambda s: s.replace('elif last_ver["result"] != "pass":', "elif False:"),
         scenario_false_pass_claim_rejected),
        ("git publish deny", lambda s: s.replace(
            'out.append(("deny", f"{what} is not allowed unless', 'out.append((None, f"{what} is not allowed unless'),
         scenario_git_publish_denied),
        ("cd changes the redirect directory", lambda s: s.replace(
            'cur = None if cur is None or re.search(r"[$`]", dest) else resolve(dest, cur)', 'cur = cur'),
         scenario_redirect_after_cd),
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
