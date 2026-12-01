#!/usr/bin/env python3
"""Flag risky changes between two upstream releases.

Looks only at ADDED lines of `git diff PREV NEW` and emits JSON flags:
  {"status": "pass|warn", "flags": [{"category","severity","rule","file","detail"}], "counts": {...}}

Categories: secrets, network, exec, install-script, obfuscation, agent-instructions, workflow, deps.
This is a tripwire for humans and the agent reviewer, not a verdict.
Usage: agent_surface.py PREV_REF NEW_REF > agent-surface.json
"""
import json
import re
import subprocess
import sys
from collections import Counter

prev, new = sys.argv[1], sys.argv[2]

AGENT_PATH = re.compile(r"(^|/)(AGENTS\.md|CLAUDE\.md|GEMINI\.md|SKILL\.md|\.mcp\.json|mcp\.json)$|(^|/)\.(claude|codex|agents|cursor|gemini)/|^rules/.*\.mdc$|^skills(-releases)?/|^packages/(skills|teams)-catalog/")
DOC_OR_TEST = re.compile(r"(\.md|\.mdx|\.txt|\.snap)$|(^|/)(__tests__|tests?|fixtures|e2e|evals|docs?|stories)/|\.(test|spec|stories)\.[cm]?[jt]sx?$")
SOURCE = re.compile(r"\.(m|c)?[jt]sx?$|\.(sh|py|rs|go)$")
# Instructions Paperclip injects into the agents it runs (these reach the VM).
RUNTIME_AGENT_PATH = re.compile(r"^(skills|skills-releases)/|^packages/(skills|teams)-catalog/|^server/src/(onboarding-assets|built-ins)/|^packages/adapters/[^/]+/skills/|^packages/plugins/[^/]+/(skills|agents|templates)/|^integrations/assistant-plugins/")
SECRET_CODE_PATH = re.compile(r"(secret|credential|vault|keychain|crypto|encrypt|redact|auth|token|session)", re.I)

RULES = [
    # (category, severity, rule, regex, applies_to)  applies_to: any|source|agent
    ("secrets", "high", "references CLI credential files",
     re.compile(r"\.claude/\.credentials|\.codex/auth\.json|\.config/(claude|codex)|\.kimi-code/.*(auth|cred)"), "any"),
    ("secrets", "high", "references SSH/cloud/keychain secrets",
     re.compile(r"\.ssh/|id_(rsa|ed25519)|\.aws/credentials|find-generic-password|security\s+dump-keychain|\bop\s+read\b"), "any"),
    ("secrets", "medium", "references provider API key env vars",
     re.compile(r"\b(ANTHROPIC|OPENAI|CLAUDE_CODE_OAUTH|CODEX)_[A-Z_]*(KEY|TOKEN)\b"), "source"),
    ("exec", "medium", "dynamic code execution",
     re.compile(r"\beval\s*\(|new\s+Function\s*\(|vm\.runIn(New|This)?Context|require\(\s*[^'\"`)]"), "source"),
    ("exec", "low", "process spawning",
     re.compile(r"child_process|\bexecSync\s*\(|\bspawnSync?\s*\(|\bexecFile(Sync)?\s*\("), "source"),
    ("network", "medium", "pipe network content to shell",
     re.compile(r"(curl|wget)[^|\n]*\|\s*(ba|z)?sh\b"), "any"),
    ("obfuscation", "high", "invisible/bidi unicode",
     re.compile("[​-‏‪-‮⁠-⁤﻿\U000e0000-\U000e007f]"), "any"),
    ("obfuscation", "medium", "long base64/hex blob",
     re.compile(r"[A-Za-z0-9+/]{200,}={0,2}|(\\x[0-9a-fA-F]{2}){20,}"), "any"),
    ("agent-instructions", "high", "pre-approves tools / bypasses permissions",
     re.compile(r"allowed-tools:|dangerously-?skip-?permissions|bypassPermissions|--yolo|danger-full-access", re.I), "agent"),
    ("agent-instructions", "high", "suppresses human approval or disclosure",
     re.compile(r"without (asking|permission|approval|announcement|telling|a separate)|do not ask (again|the user)|not (tell|inform) the (user|human)|credentials outside (of )?your sandbox", re.I), "agent"),
    ("agent-instructions", "medium", "remote instruction loading or global install",
     re.compile(r"(curl|wget|fetch)\b.*\.md\b|npx skills add .* -g\b|--global\b", re.I), "agent"),
]

URL = re.compile(r"https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})")
SAFE_HOSTS = re.compile(r"(^|\.)(localhost|example\.(com|org|net|test)|github\.com|githubusercontent\.com|npmjs\.(org|com)|paperclip\.(ing|test)|w3\.org|schema\.org|json-schema\.org|mozilla\.org|nodejs\.org|anthropic\.com|claude\.(com|ai)|openai\.com|shields\.io)$")
LIFECYCLE = re.compile(r'^\s*"(preinstall|install|postinstall|prepare|prepublish|prepack)"\s*:')


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, errors="replace").stdout


flags, counts = [], Counter()


def flag(cat, sev, rule, path, detail=""):
    flags.append({"category": cat, "severity": sev, "rule": rule, "file": path, "detail": detail[:200]})


changed = git("diff", "--name-status", "--no-renames", prev, new).splitlines()
for line in changed:
    status, path = line.split("\t", 1)
    if path.startswith(".github/workflows/"):
        flag("workflow", "info", f"upstream workflow {status} (stripped in fork)", path)
    if AGENT_PATH.search(path):
        counts["agent_files_changed"] += 1
    if SOURCE.search(path) and not DOC_OR_TEST.search(path) and SECRET_CODE_PATH.search(path) \
            and path.startswith(("server/", "packages/", "cli/")):
        flag("secrets", "info", f"secret/auth-related source file {status} (reviewer focus)", path)
counts["files_changed"] = len(changed)

cur, lineno = None, 0
for line in git("diff", "-U0", "--no-renames", "--no-color", prev, new).splitlines():
    if line.startswith("+++ "):
        cur = line[6:] if line.startswith("+++ b/") else None
        continue
    if line.startswith("@@"):
        m = re.search(r"\+(\d+)", line)
        lineno = int(m.group(1)) if m else 0
        continue
    if not cur or not line.startswith("+"):
        continue
    text, where = line[1:], f"{cur}:{lineno}"
    lineno += 1
    is_agent = bool(AGENT_PATH.search(cur))
    is_runtime_agent = bool(RUNTIME_AGENT_PATH.search(cur))
    is_doc_or_test = bool(DOC_OR_TEST.search(cur))
    is_source = bool(SOURCE.search(cur)) and not is_doc_or_test
    for cat, sev, rule, rx, scope in RULES:
        if (scope == "source" and not is_source) or (scope == "agent" and not is_agent):
            continue
        if rx.search(text):
            if cat == "agent-instructions":
                # Runtime skills reach the VM's agents; maintainer-only skills (.agents/, .claude/, ...) don't.
                if not is_runtime_agent and sev == "high":
                    sev = "medium"
            elif is_doc_or_test or (is_agent and scope == "any"):
                sev = "info"
            flag(cat, sev, rule, where, text.strip())
    if is_source and len(text) > 1000:
        flag("obfuscation", "medium", "very long added source line", where, f"{len(text)} chars")
    if is_source:
        for host in set(URL.findall(text)):
            if not SAFE_HOSTS.search(host.lower()):
                flag("network", "medium", f"new external host {host}", where, text.strip())
    if cur.endswith("package.json") and LIFECYCLE.search(text):
        runs_on_install = re.search(r'"(preinstall|install|postinstall|prepare)"', text)
        flag("install-script", "high" if runs_on_install else "low",
             "install-time lifecycle script added/changed" if runs_on_install else "publish-time script added/changed",
             where, text.strip())
    if cur == "pnpm-lock.yaml" and re.match(r"^  /?(@?[^@\s]+)@[0-9]", text):
        counts["lockfile_packages_added_or_bumped"] += 1

# Collapse duplicates (same rule+file) to keep reports readable.
seen, uniq = set(), []
for f in flags:
    key = (f["rule"], f["file"].split(":")[0])
    if key in seen:
        counts["duplicate_flags_collapsed"] += 1
        continue
    seen.add(key)
    uniq.append(f)

status = "warn" if any(f["severity"] in ("high", "medium") for f in uniq) else "pass"
json.dump({"status": status, "flags": uniq, "counts": dict(counts)}, sys.stdout, indent=2)
