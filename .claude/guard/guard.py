#!/usr/bin/env python3
"""Deterministic task-scope guard for Claude Code command hooks.

Run by the hook settings as:  guard.py <event>   (JSON hook input on stdin)

  prompt         UserPromptSubmit: starts a task contract and a git baseline, injects the short reminder
  pre            PreToolUse: allows, asks or denies Edit/Write/Bash/Agent calls before they run (fails closed)
  post           PostToolUse: records evidence and the paths the user approved through a permission prompt
  post-failure   PostToolUseFailure: records failed calls (a Bash exit code other than 0)
  batch          PostToolBatch: stops the loop when the repository delta leaves the approved scope
  stop           Stop: checks the final report against the delta and the verification ledger
  session-start  SessionStart: reports whether the guard files and hook settings are intact

  guard.py manifest    writes manifest.json (sha256 of guard.py and policy.json); run by install.sh

The task state lives outside the repository in <state_root>/<session_id>/state.json. Only these hooks write it.
Every Stop also appends one provenance record (request, actions, blocked actions, the reply, its report lines, the
status and the guard verdict) to <state_root>/<session_id>/provenance.jsonl, so what was done and what was said
can be read back from a record instead of from memory.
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
CATEGORIES = ("agents", "deps", "schema", "endpoint", "architecture", "git-history", "commit",
              "guard-maintenance", "expanded")
EVENTS = {"prompt": "UserPromptSubmit", "pre": "PreToolUse", "post": "PostToolUse",
          "post-failure": "PostToolUseFailure", "batch": "PostToolBatch", "stop": "Stop",
          "session-start": "SessionStart"}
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


def load_policy():
    try:
        with open(POLICY_FILE) as f:
            pol = json.load(f)
    except (OSError, ValueError) as e:
        raise GuardError(f"policy.json unreadable ({e})")
    for key in ("state_root", "max_verification_attempts", "max_stop_blocks", "always_writable", "protected",
                "config_ask", "categories", "git", "verification", "agent_tools", "explicit_exclusions",
                "ask_extensions", "max_deleted_lines"):
        if key not in pol:
            raise GuardError(f"policy.json: '{key}' missing")
    for rx in pol["verification"] + [r for c in pol["categories"].values() for r in
                                     c.get("commands", []) + c.get("content", [])]:
        try:
            re.compile(rx)
        except re.error as e:
            raise GuardError(f"policy.json: bad pattern {rx!r} ({e})")
    return pol


def state_root(pol):
    return os.path.realpath(os.path.expanduser(os.environ.get("CLAUDE_GUARD_STATE") or pol["state_root"]))


def expand(pattern, pol):
    p = pattern.replace("@GUARD_DIR@", GUARD_DIR).replace("@STATE_ROOT@", state_root(pol))
    return os.path.expanduser(p).replace("**", "*")


def matches(path, patterns, pol):
    return any(fnmatch.fnmatchcase(path, expand(p, pol)) for p in patterns)


def resolve(path, cwd):
    return os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))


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


def contract_of(sess, inp):
    """The current task state, or GuardError when it is missing or belongs to an earlier prompt."""
    st = sess.state
    if not isinstance(st, dict) or not isinstance(st.get("contract"), dict):
        raise GuardError("no task contract for this session (the UserPromptSubmit guard hook did not run)")
    pid = inp.get("prompt_id")
    # Queued messages each run UserPromptSubmit; a tool call may carry any of their prompt ids
    if pid and st.get("prompt_ids") and pid not in st["prompt_ids"]:
        raise GuardError("the task contract belongs to an earlier prompt (the UserPromptSubmit guard hook did not run)")
    return st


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


# ---------------------------------------------------------------- scope decisions

def approved_path(path, c):
    return any(path == a or path.startswith(a.rstrip("/") + "/") for a in c["allowed_paths"])


def category_ok(cat, path, c):
    if cat in c["approved_scope_expansion"]:
        return True
    return any(cat in a.get("categories", []) and path in a.get("paths", []) for a in c["approvals"])


def is_document(path, pol):
    """Documents (prose, office files, PDFs) need an approved path; code and other files do not."""
    return os.path.splitext(path)[1].lower() in pol["ask_extensions"]


def check_path(path, c, pol, creating=False, extra_cats=(), deleted=0, removing=False):
    """(decision, reason, categories) for writing one absolute path. decision is None, 'ask' or 'deny'.
    A document outside the approved paths asks; a code file does not. Removing the file, or deleting at least
    max_deleted_lines lines from it, asks for every file."""
    if matches(path, pol["protected"], pol):
        if "guard-maintenance" in c["approved_scope_expansion"]:
            return "ask", f"{path} is a protected guard file (guard maintenance approved)", ["guard-maintenance"]
        return "deny", (f"{path} is a protected guard file. It cannot be changed during task mode; the user must "
                        "send 'guard-allow: guard-maintenance'"), []
    if matches(path, pol["always_writable"], pol):
        return None, "", []
    cats = [n for n, cat in pol["categories"].items() if matches(path, cat.get("paths", []), pol)]
    cats += [x for x in extra_cats if x not in cats]
    missing = [x for x in cats if not category_ok(x, path, c)]
    approved = approved_path(path, c)
    if matches(path, pol["config_ask"], pol):
        return "ask", f"{path} is Claude Code configuration (hooks, settings, agents or CLAUDE.md)", cats + ["config"]
    why = []
    if not approved and is_document(path, pol):
        why.append(("new file " if creating else "") + f"{path} is outside the approved task scope")
    if removing:
        why.append(f"the command removes or empties {path}")
    elif deleted >= pol["max_deleted_lines"]:
        why.append(f"the change deletes {deleted} lines from {path}")
    if missing:
        why.append("needs explicit approval for: " + ", ".join(missing))
    return ("ask", "; ".join(why), cats) if why else (None, "", cats)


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
             "masked": False, "interpreter_write": False}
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
                for key in ("targets", "deletes", "unclear", "git"):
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
            for key in ("targets", "deletes", "unclear", "git"):
                facts[key] += sub[key]
            for key in ("deps", "publish", "interpreter_write"):
                facts[key] |= sub[key]
    if facts["masked"]:
        facts["verification"] = False
    return facts


def decide_bash(cmd, cwd, c, pol, st):
    facts = analyze_bash(cmd, cwd, pol)
    out, paths, cats = [], [], []
    state_dir = state_root(pol)
    writes = bool(facts["targets"] or facts["unclear"] or facts["interpreter_write"])
    if writes and (state_dir in cmd or GUARD_DIR in cmd):
        out.append(("deny", "the command writes near the guard files or the guard state"))
    publish = [f"git {s}" for s in facts["git"] if s in pol["git"]["publish"] or s == "alias"]
    if facts["publish"]:
        publish.append("a publish command")
    for what in publish:
        if "commit" in c["approved_scope_expansion"]:
            out.append(("ask", f"{what} (approved by the user for this task)"))
        else:
            out.append(("deny", f"{what} is not allowed unless the user sends 'guard-allow: commit'"))
    for sub in facts["git"]:
        if sub in pol["git"]["history"] or sub.endswith("-delete"):
            if "git-history" in c["approved_scope_expansion"]:
                out.append(("ask", f"git {sub} can discard work (approved by the user for this task)"))
            else:
                out.append(("deny", f"git {sub} can discard or hide existing work; not allowed unless the user "
                                    "sends 'guard-allow: git-history'"))
    if facts["deps"] and "deps" not in c["approved_scope_expansion"]:
        out.append(("ask", "dependency install or change needs explicit approval"))
        cats.append("deps")
    for tgt, tcwd in facts["targets"]:
        if re.fullmatch(r"\d+|-", tgt):
            continue
        if re.search(r"[$`*?\[\]{}]", tgt):
            out.append(("ask", f"write target {tgt!r} cannot be resolved before the command runs"))
            continue
        p = resolve(tgt, tcwd)
        d, why, pc = check_path(p, c, pol, creating=not os.path.exists(p), removing=(tgt, tcwd) in facts["deletes"])
        if d:
            out.append((d, why))
            paths.append(p)
            cats += pc
    for u in facts["unclear"]:
        out.append(("ask", f"possible file write that cannot be checked ({u})"))
    if facts["interpreter_write"]:
        out.append(("ask", "inline interpreter code that may write files; its targets are not checked"))
    if facts["verification"]:
        fails = sum(1 for e in st["ledger"] if e.get("verification") and e.get("result") == "fail")
        if fails >= c["max_verification_attempts"]:
            out.append(("deny", f"verification budget used ({fails} failed runs). Report the task as INCOMPLETE"))
    return out, paths, cats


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
    text = re.sub(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", "", prompt or "", flags=re.S)
    d = {"scope": [], "allow": [], "verify": [], "accept": [], "continue": False}
    for line in text.splitlines():
        m = re.match(r"\s*guard-(scope|allow|verify|accept|continue)\b\s*:?\s*(.*)$", line, re.I)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip()
        if key == "continue":
            d["continue"] = True
        elif key in ("scope", "allow"):
            d[key] += [x for x in re.split(r"[,\s]+", val) if x]
        elif val:
            d[key].append(val)
    return d


def on_prompt(inp, pol):
    prompt = inp.get("prompt")
    if not isinstance(prompt, str):
        raise GuardError("UserPromptSubmit input has no prompt")
    cwd = inp.get("cwd") or os.getcwd()
    d = directives(prompt)
    with Session(pol, inp.get("session_id")) as sess:
        if not isinstance(sess.state, dict):
            sess.state = {"task_seq": 0}
        st = sess.state
        if not (d["continue"] and isinstance(st.get("contract"), dict)):
            st["task_seq"] = st.get("task_seq", 0) + 1
            summary = re.sub(r"\s+", " ", re.sub(r"<pasted_content[^>]*>.*?</pasted_content[^>]*>", "[pasted text]",
                                                 prompt, flags=re.S)).strip()[:300]
            st["contract"] = {
                "task_id": f"{sess.sid}-{st['task_seq']}", "mode": "narrow", "request_summary": summary,
                "acceptance_criteria": [], "allowed_paths": [], "explicit_exclusions": pol["explicit_exclusions"],
                "allowed_verification": list(pol["verification"]),
                "max_verification_attempts": pol["max_verification_attempts"],
                "approved_scope_expansion": [], "approvals": []}
            st.update(baseline=baseline_for(cwd), ledger=[], pending={}, blocked=[], stop_blocks=0,
                      started=time.time())
        c = st["contract"]
        if inp.get("prompt_id"):
            st["prompt_ids"] = (st.get("prompt_ids", []) + [inp["prompt_id"]])[-50:]
        st["stop_blocks"] = 0
        c["allowed_paths"] += [resolve(p, cwd) for p in d["scope"] if resolve(p, cwd) not in c["allowed_paths"]]
        unknown = [a for a in d["allow"] if a.lower() not in CATEGORIES]
        c["approved_scope_expansion"] += [a.lower() for a in d["allow"]
                                          if a.lower() in CATEGORIES and a.lower() not in c["approved_scope_expansion"]]
        if "expanded" in c["approved_scope_expansion"]:
            c["mode"] = "expanded"
        c["allowed_verification"] += ["^" + re.escape(v) for v in d["verify"]]
        c["acceptance_criteria"] += d["accept"]
        sess.save()
    lines = [REMINDER, REPORT_FORMAT,
             f"Scope guard: task {c['task_id']}, mode {c['mode']}. Approved paths: "
             + (", ".join(c["allowed_paths"]) or "none yet (code files need none; a new document path asks the user)")
             + ". Removing a file or deleting many lines asks the user."]
    if c["approved_scope_expansion"]:
        lines.append("Approved expansions: " + ", ".join(c["approved_scope_expansion"]) + ".")
    if st["baseline"].get("root") is None:
        lines.append("No git repository here: the final diff check is not active for this task.")
    if unknown:
        lines.append("Ignored unknown guard-allow values: " + ", ".join(unknown) + ".")
    emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": " ".join(lines)}})


def on_pre(inp, pol):
    problems = integrity()
    if problems:
        raise GuardError("guard integrity check failed: " + "; ".join(problems))
    tool, ti = inp.get("tool_name"), inp.get("tool_input")
    if not isinstance(tool, str) or not isinstance(ti, dict):
        raise GuardError("PreToolUse input has no tool_name or tool_input")
    other_write = None
    if not (tool in EDIT_TOOLS or tool == "Bash" or tool in pol["agent_tools"]):
        if not re.search(r"(?i)write|edit|create|delete|remove|move|rename|upload|save|put", tool):
            return
        other_write = next((ti[k] for k in ("file_path", "path", "filename", "destination", "target")
                            if isinstance(ti.get(k), str) and ti[k]), None)
        if other_write is None:
            return
    cwd = inp.get("cwd") or os.getcwd()
    with Session(pol, inp.get("session_id")) as sess:
        st = contract_of(sess, inp)
        c = st["contract"]
        decisions, paths, cats, kind = [], [], [], "edit"
        if other_write is not None:
            p = resolve(other_write, cwd)
            d, why, pc = check_path(p, c, pol, creating=not os.path.exists(p))
            if d:
                decisions.append((d, f"{tool}: {why}"))
                paths.append(p)
                cats += pc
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
            d, why, pc = check_path(p, c, pol, creating=not os.path.exists(p),
                                    extra_cats=content_categories(new, old, pol),
                                    deleted=max(0, old.count("\n") - new.count("\n")))
            if d:
                decisions.append((d, why))
                paths.append(p)
                cats += pc
        elif tool == "Bash":
            cmd = ti.get("command")
            if not isinstance(cmd, str):
                raise GuardError("Bash input has no command")
            kind = "bash"
            decisions, paths, cats = decide_bash(cmd, cwd, c, pol, st)
        else:
            kind = "agent"
            if "agents" not in c["approved_scope_expansion"] and c["mode"] != "expanded":
                decisions.append(("ask", f"spawning a subagent ({ti.get('subagent_type') or 'general'}) is outside "
                                         "narrow mode"))
        decision, reason = worst(decisions)
        if decision == "ask" and inp.get("permission_mode") in ("auto", "dontAsk", "bypassPermissions"):
            decision = "deny"
            reason += (". This permission mode cannot show the user a prompt. Ask the user to send "
                       "'guard-scope: <path>' or 'guard-allow: <category>'")
        if decision == "deny":
            st.setdefault("blocked", []).append(action_record(tool, ti, paths, reason, "denied by the scope guard"))
            sess.save()
        if decision == "ask" and inp.get("tool_use_id"):
            pend = {"kind": kind, "paths": paths, "categories": sorted(set(cats)),
                    "action": action_record(tool, ti, paths, reason, "declined at the permission prompt")}
            if kind == "bash":
                pend["before"] = {p: file_state(p) for p in (delta(st["baseline"]) or [])}
            st["pending"][inp["tool_use_id"]] = pend
            sess.save()
    if decision:
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                     "permissionDecisionReason": "Scope guard: " + reason}})


def action_record(tool, ti, paths, reason, outcome):
    rec = {"ts": time.time(), "tool": tool, "paths": list(paths), "reason": reason[:300], "outcome": outcome}
    if tool == "Bash":
        rec["command"] = str(ti.get("command", ""))[:500]
    return rec


def blocked_actions(st):
    """Actions of this task that did not run: denied by the guard, or asked and never followed by a result."""
    return list(st.get("blocked", [])) + [p["action"] for p in st.get("pending", {}).values() if p.get("action")]


def action_label(a):
    return a["paths"][0]


def on_post(inp, pol, failed):
    tool, ti = inp.get("tool_name"), inp.get("tool_input") or {}
    if not (tool in EDIT_TOOLS or tool == "Bash" or tool in pol["agent_tools"]):
        return
    cwd = inp.get("cwd") or os.getcwd()
    with Session(pol, inp.get("session_id")) as sess:
        st = contract_of(sess, inp)
        c = st["contract"]
        entry = {"ts": time.time(), "tool": tool, "result": "fail" if failed else "pass", "paths": []}
        pend = st["pending"].pop(inp.get("tool_use_id") or "", None)
        if tool in EDIT_TOOLS:
            raw = ti.get("file_path") or ti.get("notebook_path")
            if isinstance(raw, str) and raw:
                entry["paths"] = [resolve(raw, cwd)]
        elif tool == "Bash":
            cmd = str(ti.get("command", ""))
            facts = analyze_bash(cmd, cwd, pol)
            entry["command"] = cmd[:500]
            entry["verification"] = facts["verification"] or (not facts["masked"] and any(
                re.search(rx, cmd) for rx in c["allowed_verification"]))
            entry["paths"] = [resolve(t, tc) for t, tc in facts["targets"]
                              if not re.fullmatch(r"\d+|-", t) and not re.search(r"[$`*?\[\]{}]", t)]
        if pend:
            approved = list(pend["paths"])
            if pend["kind"] == "bash":
                before = pend.get("before", {})
                approved += [p for p in (delta(st["baseline"]) or [])
                             if (p not in before or file_state(p) != before[p]) and not approved_path(p, c)]
            c["allowed_paths"] += [p for p in approved if p not in c["allowed_paths"]]
            c["approvals"].append({"tool_use_id": inp.get("tool_use_id"), "paths": approved,
                                   "categories": pend["categories"], "ts": entry["ts"]})
        st["ledger"].append(entry)
        sess.save()


def scope_violations(st, pol):
    c = st["contract"]
    changed = delta(st["baseline"])
    if changed is None:
        changed = sorted({p for e in st["ledger"] if e.get("result") == "pass" for p in e.get("paths", [])})
    base_dirty = {os.path.join(st["baseline"]["root"], p) for p in st["baseline"].get("dirty", {})} \
        if st["baseline"].get("root") else set()
    out = []
    for p in changed:
        if approved_path(p, c) or matches(p, pol["always_writable"], pol) or not is_document(p, pol):
            continue
        out.append(f"{p} ({'pre-existing user change modified' if p in base_dirty else 'outside the approved scope'})")
    return changed, out


def on_batch(inp, pol):
    problems = integrity()
    reasons = ["guard integrity check failed: " + "; ".join(problems)] if problems else []
    with Session(pol, inp.get("session_id")) as sess:
        st = contract_of(sess, inp)
        _, bad = scope_violations(st, pol)
        if bad:
            reasons.append("changed paths not approved for this task: " + ", ".join(bad)
                           + ". Nothing was reverted; the user decides what to keep")
        fails = sum(1 for e in st["ledger"] if e.get("verification") and e.get("result") == "fail")
        last = next((e for e in reversed(st["ledger"]) if e.get("verification")), None)
        if fails >= st["contract"]["max_verification_attempts"] and last and last["result"] == "fail":
            reasons.append(f"verification failed {fails} times (budget {st['contract']['max_verification_attempts']}). "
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
    vers =[e for e in st["ledger"] if e.get("verification")]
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


def write_provenance(sess, st, inp, reasons, pol):
    """Appends what this turn did and said to provenance.jsonl. Only the guard writes it."""
    msg = last_assistant_text(inp)
    fields = report_fields(msg)
    final = not reasons or st.get("stop_blocks", 0) >= pol["max_stop_blocks"]
    rec = {"ts": time.time(), "date": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "session_id": sess.sid,
           "task_id": st["contract"]["task_id"], "request": st["contract"].get("request_summary", ""),
           "actor": "Claude", "changed_paths": delta(st["baseline"]), "actions": st["ledger"],
           "blocked": blocked_actions(st), "reply": msg, "report": fields,
           "status": fields.get("status", "").strip(" *`.").upper() or "NONE",
           "guard_verdict": ("verified" if not reasons else
                             ("NOT verified: " if final else "sent back for correction: ") + "; ".join(reasons))}
    with open(os.path.join(sess.dir, "provenance.jsonl"), "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def on_stop(inp, pol):
    problems = integrity()
    with Session(pol, inp.get("session_id")) as sess:
        try:
            st = contract_of(sess, inp)
        except GuardError as e:
            emit({"systemMessage": f"Scope guard: final report not checked ({e})."})
            return
        reasons = (["guard integrity check failed: " + "; ".join(problems)] if problems else []) \
            + stop_reasons(inp, st, pol)
        write_provenance(sess, st, inp, reasons, pol)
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
    path = os.environ.get("CLAUDE_GUARD_SETTINGS") or pol.get("settings_file")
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
    if problems:
        emit({"systemMessage": "Scope guard NOT fully active: " + "; ".join(problems)})
    else:
        emit({"systemMessage": "Scope guard active (narrow mode default)."})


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
        if event == "prompt":
            on_prompt(inp, pol)
        elif event == "pre":
            on_pre(inp, pol)
        elif event in ("post", "post-failure"):
            on_post(inp, pol, failed=event == "post-failure")
        elif event == "batch":
            on_batch(inp, pol)
        elif event == "stop":
            on_stop(inp, pol)
        else:
            on_session_start(inp, pol)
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
