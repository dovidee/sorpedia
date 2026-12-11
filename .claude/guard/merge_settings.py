#!/usr/bin/env python3
"""Merges settings-fragment.json into a Claude Code settings file without touching unrelated entries.

usage: merge_settings.py <settings.json> <fragment.json> <guard_dir> <state_root> [<sandbox-fragment.json> <source_dir>]
Earlier guard entries (any command that runs guard.py <event>, from any directory) are replaced, so running it twice is safe.
Rules listed under remove_permissions are taken out; every other hook and permission rule is kept as it was.
With a sandbox fragment, its sandbox keys are set and its denyWrite paths are added to the existing ones."""
import json
import os
import re
import sys

GUARD_HOOK = re.compile(r"guard\.py (prompt|pre|post|post-failure|batch|stop|session-start|session-end)\s*$")


def load(path, **subst):
    with open(path) as f:
        text = f.read()
    for key, val in subst.items():
        text = text.replace(f"@{key}@", val)
    return json.loads(text)


def merge_sandbox(cfg, frag):
    sb = cfg.setdefault("sandbox", {})
    for key, val in frag.get("sandbox", {}).items():
        if key != "filesystem":
            sb[key] = val
    fs = sb.setdefault("filesystem", {})
    for key, paths in frag.get("sandbox", {}).get("filesystem", {}).items():
        cur = fs.setdefault(key, [])
        cur += [p for p in paths if p not in cur]


def main(settings_path, fragment_path, guard_dir, state_root, sandbox_path=None, source_dir=None):
    frag = load(fragment_path, GUARD_DIR=guard_dir, STATE_ROOT=state_root)
    try:
        with open(settings_path) as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    hooks = cfg.setdefault("hooks", {})
    for event, groups in frag["hooks"].items():
        kept = []
        for g in hooks.get(event, []):
            g = dict(g, hooks=[h for h in g.get("hooks", []) if not GUARD_HOOK.search(str(h.get("command", "")))])
            if g["hooks"]:
                kept.append(g)
        hooks[event] = kept + groups
    perms = cfg.setdefault("permissions", {})
    # Blanket rules the guard replaces with its own decision per call (Edit, Write and Agent)
    for kind, rules in frag.get("remove_permissions", {}).items():
        if kind in perms:
            perms[kind] = [r for r in perms[kind] if r not in rules]
    for kind, rules in frag["permissions"].items():
        cur = perms.setdefault(kind, [])
        cur += [r for r in rules if r not in cur]
    if sandbox_path:
        merge_sandbox(cfg, load(sandbox_path, STATE_ROOT=state_root, SOURCE_DIR=source_dir or guard_dir))
    tmp = settings_path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, settings_path)


if __name__ == "__main__":
    if len(sys.argv) not in (5, 7):
        sys.exit(__doc__)
    main(*sys.argv[1:])
