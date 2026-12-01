#!/usr/bin/env python3
"""Merge per-check JSON files into gates.json and print a Markdown summary.

Usage: summarize.py CHECKS_DIR OUT_GATES_JSON  (env: TAG, PREVIOUS_TAG, COMMIT, PUBLISHED_AT, RUN_URL)
Each CHECKS_DIR/<name>.json is {"status": "pass|warn|fail|skipped", ...}.
"""
import glob
import json
import os
import sys

checks_dir, out_path = sys.argv[1], sys.argv[2]
checks = {}
for path in sorted(glob.glob(os.path.join(checks_dir, "**", "*.json"), recursive=True)):
    name = os.path.splitext(os.path.basename(path))[0]
    try:
        checks[name] = json.load(open(path))
    except Exception as e:
        checks[name] = {"status": "fail", "summary": f"unreadable result: {e}"}

gates = {
    "tag": os.environ.get("TAG"),
    "previous_tag": os.environ.get("PREVIOUS_TAG"),
    "commit": os.environ.get("COMMIT"),
    "release_published_at": os.environ.get("PUBLISHED_AT"),
    "run_url": os.environ.get("RUN_URL"),
    "checks": checks,
}
json.dump(gates, open(out_path, "w"), indent=2)

icon = {"pass": "✅", "warn": "⚠️", "fail": "❌", "skipped": "⏭️"}
lines = [f"### Public scans: {gates['previous_tag']} → {gates['tag']}", "", "| Check | Status | Summary |", "|---|---|---|"]
for name, c in checks.items():
    st = c.get("status", "?")
    lines.append(f"| {name} | {icon.get(st, '❔')} {st} | {c.get('summary', '')} |")
flags = checks.get("agent-surface", {}).get("flags", []) or checks.get("agent_surface", {}).get("flags", [])
notable = [f for f in flags if f["severity"] in ("high", "medium")]
if notable:
    lines += ["", f"<details><summary>{len(notable)} notable agent-surface flags</summary>", ""]
    lines += [f"- **{f['severity']}** {f['category']}: {f['rule']} — `{f['file']}`" for f in notable[:60]]
    lines += ["", "</details>"]
lines += ["", f"Commit `{gates['commit']}` · [run]({gates['run_url']}) · Private review decides the merge."]
print("\n".join(lines))
