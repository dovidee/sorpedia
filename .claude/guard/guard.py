#!/usr/bin/env python3
"""Deterministic task-scope guard for Claude Code command hooks.

Run by the hook settings as:  guard.py <event>   (JSON hook input on stdin)

  session-start  SessionStart: checks the guard files and hook settings, creates or keeps the session workspace lease
  prompt         UserPromptSubmit: writes a fresh prompt record, continues or starts the workstream, injects the reminder
  pre            PreToolUse: allows, asks or denies Edit/Write/Bash/Agent calls before they run (fails closed)
  post           PostToolUse: records evidence and turns an approved permission prompt into a bounded grant
  post-failure   PostToolUseFailure: records failed calls (a Bash exit code other than 0)
  batch          PostToolBatch: stops the loop when the repository delta leaves the approved scope
  stop           Stop: checks the final report against the delta and the verification ledger
  session-end    SessionEnd: revokes the workspace lease and every grant of the session

  guard.py manifest    writes manifest.json (sha256 of guard.py and policy.json); run by install.sh

Authorization has three separate lifecycles:

  Session workspace lease   Ordinary development (edit, create, document changes, local checks) inside the canonical
                            repository root. Created by SessionStart, kept across prompts and compaction, ended by
                            SessionEnd, its maximum age, its idle timeout, a policy change or a changed worktree.
  Prompt record             One per UserPromptSubmit: the request, the turn's git baseline, ledger and blocked actions.
                            It never grants anything. When it is missing for a turn (the prompt hook failed), work that
                            the lease covers continues and everything that needs approval is denied.
  Elevated grant            Created only when the user approves a permission prompt the guard raised in the main
                            conversation. Bound to one exact path (with its operations and categories) or one agent
                            type, to the workstream, the policy fingerprint and an expiry. Follow-up prompts in the same
                            workstream reuse it; it never widens to other paths or operations.

A workstream groups follow-up prompts. It ends after its idle timeout or maximum age, at /clear, at SessionEnd, or when
the user sends 'guard-new'. 'guard-revoke' (all grants) or 'guard-revoke: <path or agent>' revokes immediately. Prompt
text never creates a grant, because UserPromptSubmit also fires for background subagent reports and messages from other
sessions; the two directives only narrow.

The task state lives outside the repository in <state_root>/<session_id>/state.json. Only these hooks write it.
Every Stop also appends one provenance record (request, lease, workstream, grants, actions, blocked actions, the reply,
its report lines, the status and the guard verdict) to <state_root>/<session_id>/provenance.jsonl.
"""
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

GUARD_DIR = os.path.dirname(os.path.realpath(__file__))
POLICY_FILE = os.path.join(GUARD_DIR, "policy.json")
MANIFEST_FILE = os.path.join(GUARD_DIR, "manifest.json")
HASHED = ("guard.py", "policy.json")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
FIELDS = ("changed", "verification", "scope", "status")
HOME = os.path.expanduser("~")
EVENTS = {"prompt": "UserPromptSubmit", "pre": "PreToolUse", "post": "PostToolUse",
          "post-failure": "PostToolUseFailure", "batch": "PostToolBatch", "stop": "Stop",
          "session-start": "SessionStart", "session-end": "SessionEnd"}
NO_PROMPT_MODES = ("dontAsk", "bypassPermissions")
REMINDER = ("Smallest change that satisfies the request. Preserve existing behavior. One relevant check, then stop. "
            "Do not expand scope.")
REPORT_FORMAT = ("When files changed or an action was blocked, end the final reply with these four lines: "
                 "'Changed: <files and behavior>', 'Verification: <exact command and actual result>', "
                 "'Scope: <no unrelated changes, or the deviations>', 'Status: COMPLETE' or 'Status: INCOMPLETE'. "
                 "Name every blocked or declined write in the Changed line after the word 'blocked' "
                 "(for example 'Changed: none; blocked: Write <path>') and report Status: INCOMPLETE while it is "
                 "not done.")
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", ";;", "|&"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
WRITERS = {"cp", "mv", "install", "ln", "rsync", "tee", "touch", "truncate", "sed", "dd", "rm", "rmdir", "unlink",
           "shred", "chmod", "chown", "patch"}
DELETERS = {"rm", "rmdir", "unlink", "shred", "truncate"}
INTERPRETERS = re.compile(r"^(python[\d.]*|node|perl|ruby|php)$")
WRITE_HINT = re.compile(r"open\([^)]*['\"][wax+]|\.write\(|write_text|write_bytes|unlink\(|rename\(|rmtree|"
                        r"writeFile|appendFile|file_put_contents|fopen\(|os\.remove|shutil\.(copy|move)")
PASS_CLAIM = re.compile(r"\b(pass(ed|es)?|succeed(ed|s)?|successful(ly)?|all green|green)\b|"
                        r"\b0 (errors|failures|findings)\b", re.I)
NEGATION = re.compile(r"\b(not|never|no|ikke|n't)\b[^.;,\n]*", re.I)
RESTRICTION = re.compile(r"(?i)\b(do not|don't|dont|never|must not|ikke|aldri)\b")
PASTED = re.compile(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", re.S)
INJECTED = re.compile(r"<(task-notification|cross-session-message|system-reminder)\b", re.I)


class GuardError(Exception):
    pass


# ---------------------------------------------------------------- files, policy, integrity

def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest():
    data = {name: sha_file(os.path.join(GUARD_DIR, name)) for name in HASHED}
    with open(MANIFEST_FILE, "w") as f:
        json.dump(data, f, indent=1)
    return data


def integrity():
    """Problems with the guard files; empty when guard.py and policy.json match manifest.json."""
    try:
        with open(MANIFEST_FILE) as f:
            manifest = json.load(f)
    except (OSError, ValueError) as e:
        return [f"manifest.json unreadable ({e})"]
    out = []
    for name in HASHED:
        try:
            if sha_file(os.path.join(GUARD_DIR, name)) != manifest.get(name):
                out.append(f"{name} does not match manifest.json")
        except OSError as e:
            out.append(f"{name} unreadable ({e})")
    return out


def fingerprint():
    """Short policy fingerprint: changes whenever guard.py or policy.json changes."""
    return hashlib.sha256("".join(sha_file(os.path.join(GUARD_DIR, n)) for n in HASHED).encode()).hexdigest()[:16]


def load_policy():
    try:
        with open(POLICY_FILE) as f:
            pol = json.load(f)
    except (OSError, ValueError) as e:
        raise GuardError(f"policy.json unreadable ({e})")
    for key in ("state_root", "max_verification_attempts", "max_stop_blocks", "always_writable", "protected",
                "config_ask", "categories", "git", "verification", "agent_tools", "explicit_exclusions",
                "ask_extensions", "max_deleted_lines", "lease", "workstream", "read_only_agents", "secrets",
                "ask_commands"):
        if key not in pol:
            raise GuardError(f"policy.json: '{key}' missing")
    for section in ("lease", "workstream"):
        for key in ("max_hours", "idle_minutes"):
            if not isinstance(pol[section].get(key), (int, float)) or pol[section][key] <= 0:
                raise GuardError(f"policy.json: '{section}.{key}' must be a positive number")
    for rx in pol["verification"] + [r for c in pol["categories"].values() for r in
                                     c.get("commands", []) + c.get("content", [])] \
            + [r for rules in pol["ask_commands"].values() for r in rules]:
        try:
            re.compile(rx)
        except re.error as e:
            raise GuardError(f"policy.json: bad pattern {rx!r} ({e})")
    return pol


def state_root(pol):
    return os.path.realpath(os.path.expanduser(os.environ.get("CLAUDE_GUARD_STATE") or pol["state_root"]))


def settings_path(pol):
    return os.environ.get("CLAUDE_GUARD_SETTINGS") or pol.get("settings_file")


def expand(pattern, pol):
    p = pattern.replace("@GUARD_DIR@", GUARD_DIR).replace("@STATE_ROOT@", state_root(pol))
    return os.path.expanduser(p).replace("**", "*")


def matches(path, patterns, pol):
    return any(fnmatch.fnmatchcase(path, expand(p, pol)) for p in patterns)


def resolve(path, cwd):
    return os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))


def within(path, root):
    return bool(root) and (path == root or path.startswith(root.rstrip("/") + "/"))


def line_count(path):
    try:
        if os.path.isfile(path) and os.path.getsize(path) < 4 << 20:
            with open(path, encoding="utf-8", errors="replace") as f:
                return sum(1 for _ in f)
    except OSError:
        pass
    return 0


# ---------------------------------------------------------------- session state

class Session:
    """Locked read-modify-write of one session's state.json."""

    def __init__(self, pol, session_id):
        sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))[:80]
        if not sid:
            raise GuardError("hook input has no session_id")
        self.sid = sid
        self.dir = os.path.join(state_root(pol), sid)
        self.file = os.path.join(self.dir, "state.json")

    def __enter__(self):
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        self.lock = open(os.path.join(self.dir, ".lock"), "w")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        try:
            with open(self.file) as f:
                self.state = json.load(f)
        except FileNotFoundError:
            self.state = None
        except ValueError as e:
            raise GuardError(f"state.json is not valid JSON ({e})")
        return self

    def save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=1)
        os.replace(tmp, self.file)

    def __exit__(self, *exc):
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        self.lock.close()

    def log(self, rec):
        """Appends one record to provenance.jsonl. Only the guard writes it."""
        rec = dict({"ts": time.time(), "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "session_id": self.sid}, **rec)
        with open(os.path.join(self.dir, "provenance.jsonl"), "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record_of(sess, inp):
    """(state, stale). stale is True when this turn has no valid prompt record: the state or its contract is missing,
    or the tool call carries a prompt id the UserPromptSubmit guard hook never recorded."""
    st = sess.state if isinstance(sess.state, dict) else {}
    pid = inp.get("prompt_id")
    if not isinstance(st.get("contract"), dict):
        return st, "no prompt record for this session (the UserPromptSubmit guard hook did not run)"
    # Queued messages each run UserPromptSubmit; a tool call may carry any of their prompt ids
    if pid and st.get("prompt_ids") and pid not in st["prompt_ids"]:
        return st, "the prompt record belongs to an earlier prompt (the UserPromptSubmit guard hook did not run)"
    return st, None


def note_stale(sess, st, inp, why):
    """Records once per prompt id that the turn runs without a prompt record, for provenance."""
    pid = inp.get("prompt_id") or "unknown"
    fails = st.setdefault("prompt_failures", [])
    if not any(f.get("prompt_id") == pid for f in fails):
        fails.append({"prompt_id": pid, "ts": time.time(), "reason": why})
        st["prompt_failures"] = fails[-20:]
        sess.state = st
        sess.save()
        sess.log({"event": "prompt-record-missing", "prompt_id": pid, "reason": why})


# ---------------------------------------------------------------- git baseline and delta

def git(root, *args):
    r = subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=15)
    if r.returncode:
        raise GuardError(f"git {' '.join(args)} failed: {r.stderr.decode(errors='replace').strip()[:200]}")
    return r.stdout


def repo_root(cwd):
    try:
        return git(cwd, "rev-parse", "--show-toplevel").decode().strip() or None
    except (GuardError, OSError, subprocess.SubprocessError):
        return None


def git_dir(root):
    try:
        return git(root, "rev-parse", "--absolute-git-dir").decode().strip() or None
    except (GuardError, OSError, subprocess.SubprocessError):
        return None


def file_state(path):
    if os.path.isfile(path):
        return sha_file(path)
    return "<dir>" if os.path.isdir(path) else None


def snapshot(root):
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    paths = [e[3:].decode("utf-8", "surrogateescape") for e in out.split(b"\0") if len(e) > 3]
    return {p: file_state(os.path.join(root, p)) for p in paths}


def baseline_for(cwd):
    root = repo_root(cwd)
    if not root:
        return {"root": None}
    try:
        head = git(root, "rev-parse", "HEAD").decode().strip()
    except GuardError:
        head = None
    return {"root": root, "head": head, "dirty": snapshot(root)}


def delta(baseline):
    """Repository paths (absolute) the task changed since the baseline, or None without a git baseline."""
    root = baseline.get("root")
    if not root:
        return None
    base, now = baseline["dirty"], snapshot(root)
    out = []
    for p in sorted(set(base) | set(now)):
        if p not in base or file_state(os.path.join(root, p)) != base[p]:
            out.append(os.path.join(root, p))
    return out


# ---------------------------------------------------------------- lease, workstream, grants

def workspace_root(cwd, pol):
    """The canonical root a lease may cover: the git top level, else the directory itself. Never /, the home
    directory or an ancestor of it, and never a guard or state location."""
    root = os.path.realpath(repo_root(cwd) or cwd)
    home = os.path.realpath(HOME)
    if root == "/" or root == home or home.startswith(root.rstrip("/") + "/"):
        return None, f"{root} is the home directory, the file system root or an ancestor of the home directory"
    if matches(root, pol["protected"], pol) or within(root, state_root(pol)) or within(root, GUARD_DIR):
        return None, f"{root} holds guard files or guard state"
    return root, None


def new_lease(sid, cwd, pol, now):
    root, why = workspace_root(cwd, pol)
    if not root:
        return None, why
    return {"id": f"lease-{sid[:12]}-{int(now)}", "root": root, "git_dir": git_dir(root), "created": now,
            "last_used": now, "fingerprint": fingerprint()}, None


def lease_problem(lease, pol, now):
    """Why the lease does not cover ordinary work now, or None when it is valid."""
    if not isinstance(lease, dict):
        return "no session workspace lease"
    lp = pol["lease"]
    if now - lease["created"] > lp["max_hours"] * 3600:
        return "the workspace lease reached its maximum age"
    if now - lease["last_used"] > lp["idle_minutes"] * 60:
        return "the workspace lease expired after being idle"
    if lease.get("fingerprint") != fingerprint():
        return "the guard policy changed after the workspace lease was created"
    if not os.path.isdir(lease["root"]) or git_dir(lease["root"]) != lease.get("git_dir"):
        return "the repository or worktree identity changed after the workspace lease was created"
    return None


def workstream_live(ws, pol, now):
    wp = pol["workstream"]
    return (isinstance(ws, dict) and now - ws["started"] <= wp["max_hours"] * 3600
            and now - ws["last_active"] <= wp["idle_minutes"] * 60)


def active_grants(st, pol, now):
    ws = st.get("workstream")
    if not workstream_live(ws, pol, now):
        return []
    fp = fingerprint()
    return [g for g in ws.get("grants", []) if g.get("expires", 0) >= now and g.get("fingerprint") == fp]


def find_grant(grants, kind, target):
    return next((g for g in grants if g["kind"] == kind and g["target"] == target), None)


class Ctx:
    """What the current tool call may rely on: the lease root, the active grants and the workstream's dirty files."""

    def __init__(self, st, pol, now, stale=None):
        self.stale = stale
        self.lease_problem = lease_problem(st.get("lease"), pol, now)
        self.root = None if self.lease_problem else st["lease"]["root"]
        # Without a valid prompt record no grant is used: elevated work needs a fresh, recorded turn
        self.grants = [] if stale else active_grants(st, pol, now)
        ws = st.get("workstream") or {}
        base = ws.get("baseline") or {}
        self.dirty = {os.path.join(base["root"], p) for p in base.get("dirty", {})} if base.get("root") else set()

    def path_grant(self, path):
        return find_grant(self.grants, "path", path)


# ---------------------------------------------------------------- scope decisions

def is_document(path, pol):
    """Documents: prose, office files and PDFs."""
    return os.path.splitext(path)[1].lower() in pol["ask_extensions"]


def check_path(path, ctx, pol, creating=False, extra_cats=(), deleted=0, removing=False, file_lines=0):
    """(decision, reason, categories, ops) for writing one absolute path. decision is None, 'ask' or 'deny'."""
    if matches(path, pol["protected"], pol):
        return "deny", (f"{path} is a protected guard file. The guard is changed outside Claude Code sessions, in a "
                        "copy that install.sh tests and installs"), [], []
    if matches(path, pol["always_writable"], pol):
        return None, "", [], []
    g = ctx.path_grant(path)
    ops = ["write"] + (["delete"] if removing or deleted >= pol["max_deleted_lines"] else [])
    cats = [n for n, cat in pol["categories"].items() if matches(path, cat.get("paths", []), pol)]
    cats += [x for x in extra_cats if x not in cats]
    if matches(path, pol["config_ask"], pol):
        return "ask", (f"change Claude Code configuration {path} (hooks, settings, agents or CLAUDE.md); "
                       "approval covers this one call"), cats + ["config"], ops
    why = []
    if not within(path, ctx.root) and not g:
        where = (f"outside the repository workspace {ctx.root}" if ctx.root
                 else f"and no workspace lease covers it ({ctx.lease_problem})")
        why.append(f"{'create' if creating else 'write'} {path} {where}; approving lets this workstream write this "
                   "exact file again without asking")
    can_delete = bool(g and "delete" in g.get("ops", []))
    if removing and not can_delete:
        why.append(f"the command removes or empties {path}")
    elif (deleted >= pol["max_deleted_lines"] and not can_delete
          and (not is_document(path, pol) or deleted * 2 > file_lines)):
        why.append(f"the change deletes {deleted} lines from {path}")
    if is_document(path, pol) and path in ctx.dirty and not g:
        why.append(f"{path} holds uncommitted changes made before this workstream started")
    missing = [x for x in cats if not (g and x in g.get("categories", []))]
    if missing:
        why.append("needs explicit approval for: " + ", ".join(missing))
    return ("ask", "; ".join(why), cats, ops) if why else (None, "", cats, ops)


def content_categories(new, old, pol):
    out = []
    for name, cat in pol["categories"].items():
        for rx in cat.get("content", []):
            if len(re.findall(rx, new or "")) > len(re.findall(rx, old or "")):
                out.append(name)
                break
    return out


def split_newlines(cmd):
    """Unquoted newlines end a command in the shell; shlex would read them as spaces."""
    out, quote, esc = [], None, False
    for ch in cmd:
        if esc:
            esc = False
        elif ch == "\\" and quote != "'":
            esc = True
        elif quote:
            quote = None if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            out.append(" ; ")
            continue
        out.append(ch)
    return "".join(out)


def tokens(cmd):
    lex = shlex.shlex(split_newlines(cmd), posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


def segments(toks):
    """[(words, separator_after)] for each simple command."""
    out, seg = [], []
    for t in toks:
        if t in SEPARATORS or (t and set(t) <= set(";&|()")):
            if seg:
                out.append((seg, t))
            seg = []
        else:
            seg.append(t)
    if seg:
        out.append((seg, None))
    return out


PREFIX_VALUE_OPTS = {"sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U"}, "env": {"-u", "-C", "-S"},
                     "nice": {"-n"}, "xargs": {"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"}, "timeout": {"-s", "-k"},
                     "command": set(), "exec": {"-a"}, "nohup": set(), "time": set()}


def strip_prefix(words):
    """The words of the command that actually runs, without wrappers such as sudo, env, xargs or timeout."""
    words = list(words)
    if words:
        words[0] = words[0].lstrip("`")
    i = 0
    while i < len(words):
        w = words[i]
        if re.fullmatch(r"[A-Za-z_]\w*=.*", w) or w in ("!", "{", "}", "then", "do", "else", "elif"):
            i += 1
        elif w in PREFIX_VALUE_OPTS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or re.fullmatch(r"[A-Za-z_]\w*=.*", words[i])):
                i += 2 if words[i] in PREFIX_VALUE_OPTS[w] else 1
            if w == "timeout" and i < len(words) and re.fullmatch(r"[\d.]+[smhd]?", words[i]):
                i += 1
        else:
            break
    return words[i:]


def writer_targets(words):
    """Files a writer command modifies; returns (targets, unclear) where unclear names a write with unknown targets."""
    name = os.path.basename(words[0])
    args = [w for w in words[1:] if not w.startswith("-")]
    if name == "dd":
        return [w[3:] for w in words[1:] if w.startswith("of=")], None
    if name == "sed":
        if not any(w.startswith("-i") or w == "--in-place" for w in words[1:]):
            return [], None
        has_e = any(w in ("-e", "--expression") for w in words[1:])
        return (args if has_e else args[1:]), None
    if name in ("cp", "mv", "install", "ln", "rsync"):
        return args[-1:], None if args else f"{name} without a clear target"
    if name in ("chmod", "chown"):
        return args[1:], None
    if name == "truncate":
        return [a for i, a in enumerate(words[1:]) if not a.startswith("-") and words[i] not in ("-s", "--size")], None
    if name in ("curl", "wget"):
        out = [words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-o", "--output", "-O", "--output-document")]
        return out, None
    if name == "patch":
        return [], "patch"
    return args, None


def unclear_writer(words):
    name = os.path.basename(words[0])
    opts = [w for w in words[1:] if w.startswith("-")]
    if name in ("perl", "ruby") and any(re.match(r"-\w*i", o) for o in opts):
        return f"{name} -i"
    if name in ("awk", "gawk") and "inplace" in words:
        return "awk -i inplace"
    if name == "find" and any(w in ("-delete", "-exec", "-execdir", "-ok", "-fprint") for w in words):
        return "find with -delete or -exec"
    if name == "tar" and any(re.match(r"-?\w*x", o) for o in (words[1:2] + opts)):
        return "tar extract"
    if name in ("unzip", "gunzip", "bunzip2", "unxz", "ed", "ex"):
        return name
    return None


def git_subcommand(rest):
    """(subcommand, args) after 'git' and its global options; 'alias' when the command defines an alias."""
    alias = False
    while rest and rest[0].startswith("-"):
        opt = rest[0]
        if opt in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env",
                   "--exec-path") and len(rest) > 1:
            alias |= opt in ("-c", "--config-env") and rest[1].startswith("alias.")
            rest = rest[2:]
        else:
            alias |= "alias." in opt
            rest = rest[1:]
    if alias:
        return "alias", rest
    return (rest[0], rest[1:]) if rest else (None, [])


def analyze_bash(cmd, cwd, pol, depth=0):
    """Deterministic facts about a shell command: write targets, git subcommands, dependency and publish use."""
    facts = {"targets": [], "deletes": [], "unclear": [], "git": [], "deps": False, "publish": False, "verification": False,
             "masked": False, "interpreter_write": False, "lines": []}
    try:
        toks = tokens(cmd)
    except ValueError:
        if re.search(r"[>]|\b(tee|cp|mv|sed|dd|touch|rm|truncate|install|ln|chmod|chown|git)\b", cmd):
            facts["unclear"].append("the command could not be parsed")
        return facts
    segs = segments(toks)
    facts["masked"] = any(sep not in ("&&", None) for _, sep in segs)
    cur = cwd

    def target(t):
        if cur is None:
            facts["unclear"].append(f"write to {t!r} after cd to a directory that cannot be resolved")
        else:
            facts["targets"].append((t, cur))

    for raw, _ in segs:
        for j, t in enumerate(raw):
            if t in REDIRECTS and j + 1 < len(raw):
                target(raw[j + 1])
        seg = [t for j, t in enumerate(raw) if t not in REDIRECTS and not (j and raw[j - 1] in REDIRECTS)
               and not (t.startswith(">&") or t.endswith(">&") or t in ("<", "<<", "<<<"))]
        words = strip_prefix(seg)
        if not words:
            continue
        name = os.path.basename(words[0])
        line = " ".join([name] + words[1:])
        facts["lines"].append(line)
        if name == "cd":
            dest = (words[1] if len(words) > 1 else "~").replace("${HOME}", HOME).replace("$HOME", HOME)
            cur = None if cur is None or re.search(r"[$`]", dest) else resolve(dest, cur)
            continue
        if any(re.search(rx, line) for rx in pol["verification"]):
            facts["verification"] = True
        if any(re.search(rx, line) for rx in pol["categories"].get("deps", {}).get("commands", [])):
            facts["deps"] = True
        if any(re.search(rx, line) for rx in pol["git"].get("publish_commands", [])):
            facts["publish"] = True
        if name == "git":
            sub, args = git_subcommand(words[1:])
            if sub in ("branch", "tag") and any(a in ("-d", "-D", "--delete", "-f", "--force", "-m", "-M")
                                                for a in args):
                sub = f"{sub}-delete"
            if sub == "apply":
                facts["unclear"].append("git apply")
            if sub:
                facts["git"].append(sub)
        elif name in ("bash", "sh", "zsh", "dash") and "-c" in words[1:]:
            j = words.index("-c")
            if j + 1 < len(words) and depth < 3 and cur is not None:
                sub = analyze_bash(words[j + 1], cur, pol, depth + 1)
                for key in ("targets", "deletes", "unclear", "git", "lines"):
                    facts[key] += sub[key]
                for key in ("deps", "publish", "interpreter_write"):
                    facts[key] |= sub[key]
            else:
                facts["unclear"].append("nested shell command")
        elif name == "eval":
            facts["unclear"].append("eval")
        elif name in WRITERS or name in ("curl", "wget"):
            targets, unclear = writer_targets([name] + words[1:])
            for t in targets:
                target(t)
                if name in DELETERS and cur is not None:
                    facts["deletes"].append((t, cur))
            if unclear:
                facts["unclear"].append(unclear)
            if "xargs" in seg[:len(seg) - len(words)]:
                facts["unclear"].append(f"xargs {name} with targets from input")
        elif unclear_writer([name] + words[1:]):
            facts["unclear"].append(unclear_writer([name] + words[1:]))
        elif INTERPRETERS.match(name) and WRITE_HINT.search(cmd):
            facts["interpreter_write"] = True
    if depth < 3:
        for m in re.finditer(r"\$\(([^()]*)\)|`([^`]*)`", cmd):
            sub = analyze_bash(m.group(1) or m.group(2) or "", cwd, pol, depth + 1)
            for key in ("targets", "deletes", "unclear", "git", "lines"):
                facts[key] += sub[key]
            for key in ("deps", "publish", "interpreter_write"):
                facts[key] |= sub[key]
    if facts["masked"]:
        facts["verification"] = False
    return facts


def strict_sandbox(pol):
    """The managed Bash sandbox settings when they make the OS sandbox a hard boundary, else None: enabled, Claude
    Code refuses to start without it, and no command may retry outside it."""
    try:
        with open(settings_path(pol)) as f:
            sb = json.load(f).get("sandbox") or {}
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if sb.get("enabled") is True and sb.get("failIfUnavailable") is True and sb.get("allowUnsandboxedCommands") is False:
        return sb
    return None


def contained_by_sandbox(facts, ti, cwd, ctx, pol):
    """True when the OS sandbox confines the command's file writes to the leased workspace and the temp directory."""
    sb = strict_sandbox(pol)
    if not sb or not ctx.root or not within(os.path.realpath(cwd), ctx.root) or ti.get("dangerouslyDisableSandbox"):
        return False
    if ((sb.get("filesystem") or {}).get("allowWrite") or (sb.get("filesystem") or {}).get("disabled")
            or sb.get("allowNestedUserNamespaces")):
        return False
    excluded = sb.get("excludedCommands") or []
    return not any(fnmatch.fnmatchcase(line, pat) for line in facts["lines"] for pat in excluded)


def secret_refs(cmd, cwd, pol):
    """Secret files (policy 'secrets') a shell command names."""
    try:
        toks = tokens(cmd)
    except ValueError:
        toks = cmd.split()
    out = []
    for t in toks:
        t = t.split("=", 1)[1] if t.startswith("-") and "=" in t else t
        if t and ("/" in t or t.startswith((".", "~"))) and matches(resolve(t, cwd), pol["secrets"], pol):
            out.append(resolve(t, cwd))
    return out


def decide_bash(cmd, ti, cwd, ctx, pol, st, read_only):
    facts = analyze_bash(cmd, cwd, pol)
    out, specs = [], []
    for p in secret_refs(cmd, cwd, pol):
        out.append(("ask", f"the command reads or names the secret file {p}; approval covers this one command"))
    for label, rules in pol["ask_commands"].items():
        if any(re.search(rx, line) for rx in rules for line in facts["lines"]):
            out.append(("ask", f"{label} command with effects outside the workspace or on stored data; approval "
                               "covers this one command"))
    state_dir = state_root(pol)
    writes = bool(facts["targets"] or facts["unclear"] or facts["interpreter_write"])
    if writes and (state_dir in cmd or GUARD_DIR in cmd):
        out.append(("deny", "the command writes near the guard files or the guard state"))
    publish = [f"git {s}" for s in facts["git"] if s in pol["git"]["publish"] or s == "alias"]
    if facts["publish"]:
        publish.append("a publish command")
    for what in publish:
        out.append(("deny", f"{what} is reserved to the user (commits, pushes and releases are not run by Claude)"))
    for sub in facts["git"]:
        if sub in pol["git"]["history"] or sub.endswith("-delete"):
            out.append(("ask", f"git {sub} can discard or hide existing work; approval covers this one command"))
    if facts["deps"]:
        out.append(("ask", "dependency install or change; approval covers this one command"))
    if read_only:
        real = [t for t, _ in facts["targets"] if not re.fullmatch(r"\d+|-|/dev/(null|stdout|stderr)", t)]
        if real or facts["unclear"] or facts["interpreter_write"] or facts["git"] and any(
                s not in ("status", "log", "diff", "show", "blame", "grep", "ls-files", "rev-parse")
                for s in facts["git"]):
            out.append(("deny", f"the {read_only} agent is read only; this command can change files"))
        return out, specs, facts
    for tgt, tcwd in facts["targets"]:
        if re.fullmatch(r"\d+|-", tgt):
            continue
        if re.search(r"[$`*?\[\]{}]", tgt):
            if not contained_by_sandbox(facts, ti, cwd, ctx, pol):
                out.append(("ask", f"write target {tgt!r} cannot be resolved before the command runs"))
            continue
        p = resolve(tgt, tcwd)
        d, why, pc, ops = check_path(p, ctx, pol, creating=not os.path.exists(p),
                                     removing=(tgt, tcwd) in facts["deletes"])
        if d:
            out.append((d, why))
            specs.append({"kind": "path", "target": p, "categories": pc, "ops": ops})
    if (facts["unclear"] or facts["interpreter_write"]) and not contained_by_sandbox(facts, ti, cwd, ctx, pol):
        for u in facts["unclear"]:
            out.append(("ask", f"possible file write that cannot be checked ({u})"))
        if facts["interpreter_write"]:
            out.append(("ask", "inline interpreter code that may write files; its targets are not checked and no "
                               "strict OS sandbox contains them"))
    if facts["verification"]:
        fails = sum(1 for e in st.get("ledger", []) if e.get("verification") and e.get("result") == "fail")
        limit = (st.get("contract") or {}).get("max_verification_attempts", pol["max_verification_attempts"])
        if fails >= limit:
            out.append(("deny", f"verification budget used ({fails} failed runs). Report the task as INCOMPLETE"))
    return out, specs, facts


def worst(decisions):
    for level in ("deny", "ask"):
        reasons = [r for d, r in decisions if d == level]
        if reasons:
            return level, "; ".join(reasons)
    return None, ""


# ---------------------------------------------------------------- events

def emit(obj):
    print(json.dumps(obj))


def directives(prompt):
    """Narrowing directives only. Prompt text never grants anything."""
    text = PASTED.sub("", prompt or "")
    d = {"new": False, "revoke": None, "legacy": []}
    for line in text.splitlines():
        m = re.match(r"\s*guard-(new|revoke|scope|allow|verify|accept|continue)\b\s*:?\s*(.*)$", line, re.I)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip()
        if key == "new":
            d["new"] = True
        elif key == "revoke":
            d["revoke"] = (d["revoke"] or []) + [x for x in re.split(r"[,\s]+", val) if x] if val else ["*"]
        else:
            d["legacy"].append(f"guard-{key}")
    return d


def restrictions_of(prompt):
    """Lines of a genuine user prompt that state a restriction, kept as a reminder for the workstream."""
    if INJECTED.search(prompt or ""):
        return []
    text = PASTED.sub("", prompt or "")
    return [re.sub(r"\s+", " ", x).strip()[:200] for x in re.split(r"(?<=[.!?])\s+|\n", text)
            if RESTRICTION.search(x) and not x.strip().lower().startswith("guard-")]


def new_workstream(st, sid, cwd, now):
    st["ws_seq"] = st.get("ws_seq", 0) + 1
    return {"id": f"{sid[:12]}-ws{st['ws_seq']}", "started": now, "last_active": now, "grants": [],
            "restrictions": [], "baseline": baseline_for(cwd)}


def revoke(sess, ws, targets, cwd, reason):
    if not ws:
        return []
    keep, gone = [], []
    for g in ws.get("grants", []):
        hit = "*" in targets or g["target"] in targets or g["target"] in [resolve(t, cwd) for t in targets]
        (gone if hit else keep).append(g)
    ws["grants"] = keep
    if gone:
        sess.log({"event": "grants-revoked", "workstream_id": ws["id"], "reason": reason,
                  "grants": [g["id"] for g in gone]})
    return gone


def on_prompt(inp, pol):
    prompt = inp.get("prompt")
    if not isinstance(prompt, str):
        raise GuardError("UserPromptSubmit input has no prompt")
    cwd = inp.get("cwd") or os.getcwd()
    d = directives(prompt)
    now = time.time()
    with Session(pol, inp.get("session_id")) as sess:
        st = sess.state if isinstance(sess.state, dict) else {"task_seq": 0}
        sess.state = st
        lease_note = None
        if "lease" not in st:
            # First prompt of a session whose SessionStart guard hook did not run (for example the guard was
            # installed mid-session). The lease is low risk and validated like one made at SessionStart.
            st["lease"], lease_note = new_lease(sess.sid, cwd, pol, now)
            sess.log({"event": "lease-created", "via": "first prompt", "lease": st["lease"], "refused": lease_note})
        ws = st.get("workstream")
        if d["new"] or not workstream_live(ws, pol, now):
            if ws:
                sess.log({"event": "workstream-closed", "workstream_id": ws["id"],
                          "reason": "guard-new" if d["new"] else "idle timeout or maximum age",
                          "grants": [g["id"] for g in ws.get("grants", [])]})
            ws = st["workstream"] = new_workstream(st, sess.sid, cwd, now)
        if d["revoke"]:
            revoke(sess, ws, d["revoke"], cwd, "guard-revoke")
        ws["last_active"] = now
        ws["restrictions"] = (ws.get("restrictions", []) + [r for r in restrictions_of(prompt)
                                                            if r not in ws.get("restrictions", [])])[-10:]
        st["task_seq"] = st.get("task_seq", 0) + 1
        summary = re.sub(r"\s+", " ", PASTED.sub("[pasted text]", prompt)).strip()[:300]
        st["contract"] = {
            "task_id": f"{sess.sid}-{st['task_seq']}", "workstream_id": ws["id"], "prompt_id": inp.get("prompt_id"),
            "created": now, "request_summary": summary, "explicit_exclusions": pol["explicit_exclusions"],
            "allowed_verification": list(pol["verification"]),
            "max_verification_attempts": pol["max_verification_attempts"]}
        st.update(baseline=baseline_for(cwd), ledger=[], pending={}, blocked=[], stale_actions=[], stop_blocks=0,
                  started=now)
        if inp.get("prompt_id"):
            st["prompt_ids"] = (st.get("prompt_ids", []) + [inp["prompt_id"]])[-50:]
        sess.save()
        lease_why = lease_problem(st.get("lease"), pol, now)
        grants = active_grants(st, pol, now)
    c = st["contract"]
    lines = [REMINDER, REPORT_FORMAT, f"Scope guard: prompt record {c['task_id']}, workstream {ws['id']}."]
    if lease_why:
        lines.append(f"No workspace lease is active ({lease_note or lease_why}): every write asks the user. Run "
                     "/compact or restart the session to renew the lease.")
    else:
        lines.append(f"Workspace lease: {st['lease']['root']}. Reading, editing and creating files there, documents "
                     "included, and local checks need no approval. Writes outside it, removing files, large "
                     "deletions, configuration, dependencies, schema and subagents ask the user.")
    if grants:
        lines.append("Grants this workstream: " + ", ".join(f"{g['kind']} {g['target']}" for g in grants) + ".")
    if ws.get("restrictions"):
        lines.append("User restrictions recorded in this workstream (the latest instruction wins): "
                     + " | ".join(ws["restrictions"]))
    if st["baseline"].get("root") is None:
        lines.append("No git repository here: the final diff check is not active for this task.")
    if d["legacy"]:
        lines.append(", ".join(sorted(set(d["legacy"]))) + " no longer grant anything: the user approves at the "
                     "permission prompt instead.")
    emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": " ".join(lines)}})


def on_pre(inp, pol):
    problems = integrity()
    if problems:
        raise GuardError("guard integrity check failed: " + "; ".join(problems))
    tool, ti = inp.get("tool_name"), inp.get("tool_input")
    if not isinstance(tool, str) or not isinstance(ti, dict):
        raise GuardError("PreToolUse input has no tool_name or tool_input")
    other_write = secret = None
    cwd = inp.get("cwd") or os.getcwd()
    if not (tool in EDIT_TOOLS or tool == "Bash" or tool in pol["agent_tools"]):
        named = next((ti[k] for k in ("file_path", "path", "notebook_path", "filename", "destination", "target")
                      if isinstance(ti.get(k), str) and ti[k]), None)
        if not re.search(r"(?i)write|edit|create|delete|remove|move|rename|upload|save|put", tool):
            if named is None or not matches(resolve(named, cwd), pol["secrets"], pol):
                return
            secret = resolve(named, cwd)
        else:
            other_write = named
            if other_write is None:
                return
    now = time.time()
    agent_type = inp.get("agent_type") if inp.get("agent_id") else None
    read_only = agent_type if agent_type in pol["read_only_agents"] else None
    with Session(pol, inp.get("session_id")) as sess:
        st, stale = record_of(sess, inp)
        if stale:
            note_stale(sess, st, inp, stale)
        ctx = Ctx(st, pol, now, stale)
        decisions, specs, kind = [], [], "edit"
        if secret is not None:
            kind = "read"
            decisions.append(("ask", f"{tool} reads the secret file {secret}; approval covers this one call"))
        elif other_write is not None:
            p = resolve(other_write, cwd)
            if read_only:
                decisions.append(("deny", f"the {read_only} agent is read only ({tool} writes {p})"))
            else:
                d, why, pc, ops = check_path(p, ctx, pol, creating=not os.path.exists(p))
                if d:
                    decisions.append((d, f"{tool}: {why}"))
                    specs.append({"kind": "path", "target": p, "categories": pc, "ops": ops})
        elif tool in EDIT_TOOLS:
            raw = ti.get("file_path") or ti.get("notebook_path")
            if not isinstance(raw, str) or not raw:
                raise GuardError(f"{tool} input has no file_path")
            p = resolve(raw, cwd)
            if tool == "MultiEdit":
                edits = ti.get("edits") if isinstance(ti.get("edits"), list) else []
                new = "\n".join(str(e.get("new_string", "")) for e in edits if isinstance(e, dict))
                old = "\n".join(str(e.get("old_string", "")) for e in edits if isinstance(e, dict))
            elif tool == "Write":
                new, old = str(ti.get("content", "")), ""
                if os.path.isfile(p) and os.path.getsize(p) < 4 << 20:
                    with open(p, encoding="utf-8", errors="replace") as f:
                        old = f.read()
            else:
                new, old = str(ti.get("new_string", ti.get("new_source", ""))), str(ti.get("old_string", ""))
            if read_only:
                decisions.append(("deny", f"the {read_only} agent is read only ({tool} {p})"))
            else:
                d, why, pc, ops = check_path(p, ctx, pol, creating=not os.path.exists(p),
                                             extra_cats=content_categories(new, old, pol),
                                             deleted=max(0, old.count("\n") - new.count("\n")),
                                             file_lines=line_count(p))
                if d:
                    decisions.append((d, why))
                    specs.append({"kind": "path", "target": p, "categories": pc, "ops": ops})
        elif tool == "Bash":
            cmd = ti.get("command")
            if not isinstance(cmd, str):
                raise GuardError("Bash input has no command")
            kind = "bash"
            decisions, specs, _ = decide_bash(cmd, ti, cwd, ctx, pol, st, read_only)
        else:
            kind = "agent"
            atype = str(ti.get("subagent_type") or "general-purpose")
            if read_only:
                decisions.append(("deny", f"the {read_only} agent is read only and cannot start other agents"))
            elif not find_grant(ctx.grants, "agent", atype):
                decisions.append(("ask", f"start the {atype} subagent; approving lets this workstream start {atype} "
                                         "again without asking, and no other agent type"))
                specs.append({"kind": "agent", "target": atype})
        decision, reason = worst(decisions)
        if decision == "ask" and stale:
            decision = "deny"
            reason += (f". Blocked because {stale}: actions that need approval wait for the next prompt. Work inside "
                       "the workspace lease continues")
        elif decision == "ask" and inp.get("permission_mode") in NO_PROMPT_MODES:
            decision = "deny"
            reason += (f". Permission mode {inp['permission_mode']} cannot show the user a prompt; the user can "
                       "switch to auto or manual mode to approve it")
        if decision == "deny":
            st.setdefault("blocked", []).append(action_record(tool, ti, [s["target"] for s in specs
                                                                         if s["kind"] == "path"],
                                                              reason, "denied by the scope guard"))
        if decision == "ask" and inp.get("tool_use_id"):
            pend = {"kind": kind, "specs": specs, "agent_id": inp.get("agent_id"),
                    "action": action_record(tool, ti, [s["target"] for s in specs if s["kind"] == "path"], reason,
                                            "asked; the result of a read tool is not recorded" if kind == "read"
                                            else "declined at the permission prompt")}
            if kind == "bash":
                pend["before"] = {p: file_state(p) for p in (delta(st.get("baseline") or {}) or [])}
            st.setdefault("pending", {})[inp["tool_use_id"]] = pend
        if isinstance(st.get("lease"), dict) and not ctx.lease_problem:
            st["lease"]["last_used"] = now
        if st:
            sess.state = st
            sess.save()
    if decision:
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                     "permissionDecisionReason": "Scope guard: " + reason}})


def action_record(tool, ti, paths, reason, outcome):
    rec = {"ts": time.time(), "tool": tool, "paths": list(paths), "reason": reason[:300], "outcome": outcome}
    if tool == "Bash":
        rec["command"] = str(ti.get("command", ""))[:500]
    if tool in ("Agent", "Task"):
        rec["agent"] = str(ti.get("subagent_type") or "general-purpose")
    return rec


def blocked_actions(st):
    """Actions of this task that did not run: denied by the guard, or asked and never followed by a result."""
    return list(st.get("blocked", [])) + [p["action"] for p in st.get("pending", {}).values() if p.get("action")]


def action_label(a):
    return a["paths"][0]


def make_grants(sess, st, pend, inp, pol, now):
    """Turns a permission prompt the user approved into workstream grants for exactly what was approved."""
    ws = st.get("workstream")
    if not workstream_live(ws, pol, now):
        return
    specs = list(pend.get("specs", []))
    if pend["kind"] == "bash":
        before = pend.get("before", {})
        known = {s["target"] for s in specs}
        specs += [{"kind": "path", "target": p, "categories": [], "ops": ["write", "delete"]}
                  for p in (delta(st.get("baseline") or {}) or [])
                  if (p not in before or file_state(p) != before[p]) and p not in known]
    expires = ws["started"] + pol["workstream"]["max_hours"] * 3600
    for s in specs:
        old = find_grant(ws["grants"], s["kind"], s["target"])
        if old:
            old["categories"] = sorted(set(old.get("categories", [])) | set(s.get("categories", [])))
            old["ops"] = sorted(set(old.get("ops", [])) | set(s.get("ops", [])))
            continue
        g = dict(s, id=f"{ws['id']}-g{len(ws['grants']) + 1}", scope="workstream", workstream_id=ws["id"],
                 granted=now, expires=expires, fingerprint=fingerprint(),
                 approval={"event": "permission prompt approved", "tool_use_id": inp.get("tool_use_id"),
                           "prompt_record": st["contract"]["task_id"], "prompt_id": inp.get("prompt_id"),
                           "reason": pend["action"]["reason"]})
        ws["grants"].append(g)
        sess.log({"event": "grant-created", "grant": g})


def on_post(inp, pol, failed):
    tool, ti = inp.get("tool_name"), inp.get("tool_input") or {}
    if not (tool in EDIT_TOOLS or tool == "Bash" or tool in pol["agent_tools"]):
        return
    cwd = inp.get("cwd") or os.getcwd()
    now = time.time()
    with Session(pol, inp.get("session_id")) as sess:
        st, stale = record_of(sess, inp)
        if not st:
            raise GuardError(stale)
        entry = {"ts": now, "tool": tool, "result": "fail" if failed else "pass", "paths": []}
        if inp.get("agent_id"):
            entry["agent"] = {"id": inp["agent_id"], "type": inp.get("agent_type")}
        pend = st.get("pending", {}).pop(inp.get("tool_use_id") or "", None)
        if tool in EDIT_TOOLS:
            raw = ti.get("file_path") or ti.get("notebook_path")
            if isinstance(raw, str) and raw:
                entry["paths"] = [resolve(raw, cwd)]
        elif tool == "Bash":
            cmd = str(ti.get("command", ""))
            facts = analyze_bash(cmd, cwd, pol)
            entry["command"] = cmd[:500]
            entry["verification"] = facts["verification"]
            entry["paths"] = [resolve(t, tc) for t, tc in facts["targets"]
                              if not re.fullmatch(r"\d+|-", t) and not re.search(r"[$`*?\[\]{}]", t)]
        else:
            entry["agent_type"] = str(ti.get("subagent_type") or "general-purpose")
        if stale:
            # No prompt record for this turn: keep the evidence apart and never turn it into a grant
            entry["prompt_record"] = "missing"
            st.setdefault("stale_actions", []).append(entry)
        else:
            # Approvals inside a subagent stay once-only: a subagent cannot create or renew workstream grants
            if pend and not pend.get("agent_id") and not inp.get("agent_id"):
                make_grants(sess, st, pend, inp, pol, now)
            st["ledger"].append(entry)
        sess.state = st
        sess.save()


def scope_violations(st, pol):
    """(changed paths, violations) for the turn's repository delta."""
    changed = delta(st["baseline"])
    if changed is None:
        changed = sorted({p for e in st["ledger"] if e.get("result") == "pass" for p in e.get("paths", [])})
    now = time.time()
    root = None if lease_problem(st.get("lease"), pol, now) else st["lease"]["root"]
    grants = active_grants(st, pol, now)
    base = st["baseline"]
    base_files = set(base.get("dirty", {}))
    ws_base = (st.get("workstream") or {}).get("baseline") or {}
    ws_dirty = {os.path.join(ws_base["root"], p) for p in ws_base.get("dirty", {})} if ws_base.get("root") else set()
    out = []
    for p in changed:
        if matches(p, pol["always_writable"], pol):
            continue
        g = find_grant(grants, "path", p)
        rel = os.path.relpath(p, base["root"]) if base.get("root") else p
        tracked = base.get("root") and (rel in base_files or git_tracked(base, rel))
        if matches(p, pol["protected"], pol):
            out.append(f"{p} (protected guard file changed)")
        elif g:
            continue
        elif matches(p, pol["config_ask"], pol):
            out.append(f"{p} (Claude Code configuration changed without approval)")
        elif not within(p, root):
            out.append(f"{p} (outside the repository workspace)")
        elif not os.path.lexists(p) and tracked:
            out.append(f"{p} (deleted without approval)")
        elif is_document(p, pol) and p in ws_dirty:
            out.append(f"{p} (pre-existing user change modified)")
    return changed, out


def git_tracked(base, rel):
    try:
        return bool(git(base["root"], "ls-files", "--", rel).strip())
    except (GuardError, OSError, subprocess.SubprocessError):
        return False


def on_batch(inp, pol):
    problems = integrity()
    reasons = ["guard integrity check failed: " + "; ".join(problems)] if problems else []
    with Session(pol, inp.get("session_id")) as sess:
        st, stale = record_of(sess, inp)
        if not st.get("contract"):
            # No prompt record yet: nothing to compare against. Work inside the lease is not stopped for that;
            # PreToolUse already denies everything that needs approval
            if reasons:
                emit({"continue": False, "stopReason": "Scope guard stopped the task: " + " | ".join(reasons)})
            return
        _, bad = scope_violations(st, pol)
        if bad:
            reasons.append("changed paths not approved: " + ", ".join(bad)
                           + ". Nothing was reverted; the user decides what to keep")
        c = st["contract"]
        fails = sum(1 for e in st["ledger"] if e.get("verification") and e.get("result") == "fail")
        last = next((e for e in reversed(st["ledger"]) if e.get("verification")), None)
        if fails >= c["max_verification_attempts"] and last and last["result"] == "fail":
            reasons.append(f"verification failed {fails} times (budget {c['max_verification_attempts']}). "
                           f"Task INCOMPLETE. Last failing check: {last.get('command', '')[:200]}")
    if reasons:
        emit({"continue": False, "stopReason": "Scope guard stopped the task: " + " | ".join(reasons)})


def report_fields(msg):
    fields, cur = {}, None
    for line in (msg or "").splitlines():
        m = re.match(r"^\W*(changed|verification|scope|status)\W*:\**\s*(.*)$", line, re.I)
        if m:
            cur = m.group(1).lower()
            fields[cur] = m.group(2)
        elif cur and line.strip():
            fields[cur] += "\n" + line
    return fields


def claimed_paths(text):
    found = set()
    for tok in re.findall(r"[\w@~./-]*[\w-]\.[A-Za-z0-9]{1,8}\b|[\w.-]+(?:/[\w.-]+)+", text):
        tok = re.sub(r":\d+(:\d+)?$", "", tok.strip("`'\"()[],.;:"))
        if "/" in tok or re.search(r"\.[A-Za-z][A-Za-z0-9]{0,7}$", tok):
            found.add(tok.lstrip("./") if tok.startswith("./") else tok)
    return found


def same_path(abs_path, claim):
    claim = claim.rstrip("/")
    return abs_path == claim or abs_path.endswith("/" + claim.lstrip("/"))


def last_assistant_text(inp):
    msg = inp.get("last_assistant_message")
    if isinstance(msg, str):
        return msg
    path = inp.get("transcript_path")
    text = ""
    try:
        with open(path) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                m = rec.get("message") or {}
                if rec.get("type") == "assistant" and isinstance(m.get("content"), list):
                    parts = [b.get("text", "") for b in m["content"] if isinstance(b, dict) and b.get("type") == "text"]
                    if any(parts):
                        text = "\n".join(parts)
    except (OSError, TypeError):
        pass
    return text


def stop_reasons(inp, st, pol):
    msg = last_assistant_text(inp)
    changed, bad = scope_violations(st, pol)
    writes = [e for e in st["ledger"] if e.get("paths") and e.get("result") == "pass"
              and not all(matches(p, pol["always_writable"], pol) for p in e["paths"])]
    done = set(changed) | {p for e in writes for p in e["paths"]}
    # Blocked writes must be reported; blocked commands without a target (a commit, a re-run past the
    # verification budget, a subagent) are only recorded in provenance.jsonl
    blocked = [a for a in blocked_actions(st) if a["paths"] and not all(p in done for p in a["paths"])]
    if not changed and not writes and not blocked:
        return []
    reasons = []
    fields = report_fields(msg)
    missing = [f.capitalize() + ":" for f in FIELDS if f not in fields]
    if missing:
        reasons.append("the final reply lacks the report lines " + ", ".join(missing))
    status = fields.get("status", "").strip(" *`.")
    complete = bool(re.fullmatch(r"(?i)complete", status))
    if "status" in fields and not complete and not re.fullmatch(r"(?i)incomplete|blocked", status):
        reasons.append(f"Status must be COMPLETE or INCOMPLETE, not {status!r}")
    if blocked:
        labels = sorted({action_label(a) for a in blocked})
        if complete:
            reasons.append("Status COMPLETE, but these writes were blocked and did not run: " + ", ".join(labels))
        text = fields.get("changed", "")
        unnamed = [x for x in labels if "blocked" not in text.lower()
                   or not (x in text or os.path.basename(x) in text)]
        if "changed" in fields and unnamed:
            reasons.append("the Changed line does not name the blocked writes after the word 'blocked': "
                           + ", ".join(unnamed))
    vers = [e for e in st["ledger"] if e.get("verification")]
    last_ver = vers[-1] if vers else None
    last_write = max((e["ts"] for e in writes), default=0)
    if complete:
        if bad:
            reasons.append("Status COMPLETE, but changed paths were not approved: " + ", ".join(bad))
        if not last_ver:
            reasons.append("Status COMPLETE, but no verification command was run in this task")
        elif last_ver["result"] != "pass":
            reasons.append(f"Status COMPLETE, but the last verification failed: {last_ver.get('command', '')[:200]}")
        elif last_ver["ts"] < last_write:
            reasons.append("Status COMPLETE, but files changed after the last verification")
        else:
            words = (last_ver.get("command") or "").split()[:2]
            if words and " ".join(words) not in fields.get("verification", ""):
                reasons.append(f"the Verification line does not name the command that ran ({' '.join(words)} ...)")
    if bad and "scope" in fields:
        silent = [b for b in bad if os.path.basename(b.split(" (")[0]) not in fields["scope"]]
        if silent:
            reasons.append("the Scope line does not name the unapproved changes: " + ", ".join(silent))
    ver_text = NEGATION.sub("", fields.get("verification", ""))
    if PASS_CLAIM.search(ver_text) and (not last_ver or last_ver["result"] != "pass"):
        reasons.append("the Verification line claims a pass, but the ledger shows "
                       + ("no verification run" if not last_ver else "a failed last run"))
    if "changed" in fields:
        sentences = re.split(r"(?<=[.;])\s+|\n", fields["changed"])
        claims = claimed_paths(" ".join(x for x in sentences if not NEGATION.search(x) and "unchanged" not in x))
        blocked_paths = [p for a in blocked for p in a["paths"]]
        unknown = [x for x in claims if not any(same_path(p, x) for p in changed + blocked_paths)]
        if unknown:
            reasons.append("the Changed line names paths that did not change: " + ", ".join(sorted(unknown)))
        unnamed = [p for p in changed if not any(same_path(p, x) or os.path.basename(p) == x for x in claims)]
        if unnamed:
            reasons.append("the Changed line leaves out changed paths: " + ", ".join(unnamed))
    return reasons


def provenance_record(st, inp, pol, verdict, fields, msg, stale=None):
    c = st.get("contract") or {}
    lease = st.get("lease") if isinstance(st.get("lease"), dict) else {}
    ws = st.get("workstream") or {}
    return {"event": "stop", "task_id": c.get("task_id"), "prompt_id": inp.get("prompt_id"),
            "prompt_record": "missing: " + stale if stale else "present", "request": c.get("request_summary", ""),
            "workstream_id": ws.get("id"), "lease_id": lease.get("id"), "lease_root": lease.get("root"),
            "policy_fingerprint": fingerprint(), "grants": ws.get("grants", []),
            "restrictions": ws.get("restrictions", []), "actor": "Claude",
            "changed_paths": delta(st["baseline"]) if st.get("baseline") else None,
            "actions": st.get("ledger", []), "actions_without_prompt_record": st.get("stale_actions", []),
            "blocked": blocked_actions(st), "prompt_failures": st.get("prompt_failures", []), "reply": msg,
            "report": fields, "status": fields.get("status", "").strip(" *`.").upper() or "NONE",
            "guard_verdict": verdict}


def on_stop(inp, pol):
    problems = integrity()
    msg = last_assistant_text(inp)
    fields = report_fields(msg)
    with Session(pol, inp.get("session_id")) as sess:
        st, stale = record_of(sess, inp)
        if stale:
            note_stale(sess, st, inp, stale)
            sess.log(provenance_record(st, inp, pol, f"NOT verified: {stale}", fields, msg, stale))
            emit({"systemMessage": f"Scope guard: final report NOT verified ({stale}); provenance records the turn "
                                   "without a prompt record."})
            return
        reasons = (["guard integrity check failed: " + "; ".join(problems)] if problems else []) \
            + stop_reasons(inp, st, pol)
        final = not reasons or st.get("stop_blocks", 0) >= pol["max_stop_blocks"]
        sess.log(provenance_record(st, inp, pol, "verified" if not reasons else
                                   ("NOT verified: " if final else "sent back for correction: ") + "; ".join(reasons),
                                   fields, msg))
        if not reasons:
            return
        if st.get("stop_blocks", 0) >= pol["max_stop_blocks"]:
            emit({"systemMessage": "Scope guard: the final report is NOT verified: " + "; ".join(reasons)})
            return
        st["stop_blocks"] = st.get("stop_blocks", 0) + 1
        sess.save()
    emit({"decision": "block", "reason": "Scope guard: fix the final report once, from the recorded evidence. "
          + "; ".join(reasons) + ". " + REPORT_FORMAT + " If the task is not done, say Status: INCOMPLETE."})


def settings_problems(pol):
    path = settings_path(pol)
    try:
        with open(path) as f:
            hooks = json.load(f).get("hooks", {})
    except (OSError, ValueError, TypeError) as e:
        return [f"hook settings unreadable ({e})"]
    out = []
    me = os.path.join(GUARD_DIR, "guard.py")
    for ev, name in EVENTS.items():
        entries = [h for g in hooks.get(name, []) for h in g.get("hooks", [])
                   if me in str(h.get("command", "")) and str(h.get("command", "")).rstrip().endswith(" " + ev)]
        if not entries:
            out.append(f"{name} hook for '{ev}' missing")
        elif ev == "pre" and not any(h.get("onFailure") == "block" for h in entries):
            out.append("PreToolUse guard hook lacks onFailure: block")
    return out


def on_session_start(inp, pol):
    problems = integrity() + settings_problems(pol)
    sandbox = ("Bash sandbox strict: opaque script writes stay inside the workspace" if strict_sandbox(pol)
               else "Bash sandbox not strict: scripts whose writes cannot be checked ask the user")
    lease_msg = "no session"
    if inp.get("session_id") and not problems:
        now = time.time()
        cwd = inp.get("cwd") or os.getcwd()
        with Session(pol, inp["session_id"]) as sess:
            st = sess.state if isinstance(sess.state, dict) else {"task_seq": 0}
            sess.state = st
            lease = st.get("lease")
            root, _ = workspace_root(cwd, pol)
            if lease_problem(lease, pol, now) or not lease or lease["root"] != root:
                old = lease.get("id") if isinstance(lease, dict) else None
                st["lease"], refused = new_lease(sess.sid, cwd, pol, now)
                sess.log({"event": "lease-created", "via": f"SessionStart {inp.get('source', '')}".strip(),
                          "replaces": old, "lease": st["lease"], "refused": refused})
            else:
                lease["last_used"] = now
            if inp.get("source") == "clear" and st.get("workstream"):
                sess.log({"event": "workstream-closed", "workstream_id": st["workstream"]["id"], "reason": "/clear",
                          "grants": [g["id"] for g in st["workstream"].get("grants", [])]})
                st["workstream"] = None
            sess.save()
            lease_msg = (f"workspace lease {st['lease']['root']}" if st["lease"]
                         else f"no workspace lease ({refused}), every write asks")
    if problems:
        emit({"systemMessage": "Scope guard NOT fully active: " + "; ".join(problems)})
    else:
        emit({"systemMessage": f"Scope guard active: {lease_msg}. {sandbox}."})


def on_session_end(inp, pol):
    with Session(pol, inp.get("session_id")) as sess:
        st = sess.state if isinstance(sess.state, dict) else {}
        ws = st.get("workstream") or {}
        sess.log({"event": "session-end", "reason": inp.get("reason"),
                  "lease_revoked": (st.get("lease") or {}).get("id"), "workstream_id": ws.get("id"),
                  "grants_revoked": [g["id"] for g in ws.get("grants", [])]})
        st["lease"], st["workstream"] = None, None
        sess.state = st
        sess.save()


def main(argv):
    if len(argv) != 2 or (argv[1] not in EVENTS and argv[1] != "manifest"):
        print("usage: guard.py <" + "|".join(list(EVENTS) + ["manifest"]) + ">", file=sys.stderr)
        return 2
    event = argv[1]
    if event == "manifest":
        print(json.dumps(write_manifest()))
        return 0
    blocking = event in ("pre", "batch")
    try:
        inp = json.loads(sys.stdin.read())
        if not isinstance(inp, dict):
            raise GuardError("hook input is not a JSON object")
        pol = load_policy()
        handler = {"prompt": on_prompt, "pre": on_pre, "batch": on_batch, "stop": on_stop,
                   "session-start": on_session_start, "session-end": on_session_end}.get(event)
        if handler:
            handler(inp, pol)
        else:
            on_post(inp, pol, failed=event == "post-failure")
        return 0
    except Exception as e:  # every failure of a gate is a block, never a silent pass
        msg = f"Scope guard ({event}) failed closed: {e.__class__.__name__}: {e}"
        if event == "batch":
            emit({"continue": False, "stopReason": msg})
            return 0
        if event == "stop":
            emit({"systemMessage": msg})
            return 0
        print(msg, file=sys.stderr)
        return 2 if blocking else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
