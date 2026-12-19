"""Convert scanner output to release evidence without publishing source or raw matches."""

import argparse
import hashlib
import json
import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path, PurePosixPath

ASSIGNMENT = re.compile(
    r"""^\s*(?:(?:export|const|let|var)\s+)*(?P<keyquote>["']?)(?P<name>[a-zA-Z_]\w*)(?P=keyquote)"""
    r"""\s*[:=]\s*(?P<value>"[^"\\]*"|'[^'\\]*'|[\w.+/-]+)\s*[,;]?\s*$""",
    re.ASCII,
)


def context_id(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def source_path(value):
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError("invalid source path")
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts:
        raise ValueError("invalid source path")
    return str(path)


@lru_cache(maxsize=32)
def historical_source(commit, file):
    result = subprocess.run(
        ["git", "cat-file", "blob", f"{commit}:{file}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    if result.returncode == 0:
        return result.stdout.decode("utf-8", errors="replace").splitlines()
    return []


def assignment_context(lines, index, raw=None):
    if index < 0 or index >= len(lines) or not (assignment := ASSIGNMENT.fullmatch(lines[index])):
        return None
    name = assignment["name"]
    value = assignment["value"].strip("\"'")
    # Structured credentials can contain an endpoint or account in the same value.
    if not value or "://" in value or "=" in value or (raw is not None and raw != value):
        return None
    reference = re.compile(rf"\b{re.escape(name)}\b")
    uses = []
    for position, line in enumerate(lines):
        if position == index or not reference.search(line):
            continue
        other = ASSIGNMENT.fullmatch(line)
        if other and other["name"] == name:
            return None
        uses.append(line.strip())
    declaration = lines[index].strip()
    start = assignment.start("value") - (len(lines[index]) - len(lines[index].lstrip()))
    end = start + len(assignment["value"])
    return name, context_id("assignment-v1", declaration[:start], declaration[end:], uses)


def trufflehog(path):
    findings = []
    for line in path.read_text(encoding="utf-8").splitlines():
        result = json.loads(line)
        location = result["SourceMetadata"]["Data"]["Git"]
        commit, file, line = location["commit"], source_path(location["file"]), location["line"]
        rule, verified, raw = result["DetectorName"], result["Verified"], result["Raw"]
        if (not re.fullmatch(r"[a-f0-9]{40}", commit) or type(line) is not int or line < 1
                or type(verified) is not bool or not isinstance(raw, str) or not raw
                or not re.fullmatch(r"[A-Za-z0-9_. -]+", rule)):
            raise ValueError("invalid TruffleHog finding")
        finding = {"rule": rule, "file": file, "commit": commit, "line": line, "verified": verified}
        scope = assignment_context(historical_source(commit, file), line - 1, raw)
        if scope:
            finding["variable"], finding["context"] = scope
        else:
            finding["context"] = context_id("historical-line-v1", commit, line)
        findings.append(finding)
    verified = sum(finding["verified"] for finding in findings)
    return {"verified": verified, "unverified": len(findings) - verified, "findings": findings,
            "summary": f"{verified} verified, {len(findings) - verified} unverified secret matches"}


def semgrep(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if report["errors"] != [] or not isinstance(report["results"], list):
        raise ValueError("Semgrep reported incomplete coverage")
    counts = Counter()
    findings = []
    for result in report["results"]:
        severity = result["extra"]["severity"]
        counts[severity] += 1
        if severity != "ERROR":
            continue
        file, rule = source_path(result["path"]), result["check_id"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", rule):
            raise ValueError("invalid Semgrep rule")
        start, end = result["start"], result["end"]
        # A tracked source file can be a symlink. Read the committed Git blob.
        lines = historical_source("HEAD", file)
        if not 1 <= start["line"] <= end["line"] <= len(lines):
            raise ValueError("Semgrep location outside of the candidate source")
        matched = lines[start["line"] - 1:end["line"]]
        scope = None
        if rule.startswith("generic.secrets.") and start["line"] == end["line"]:
            scope = assignment_context(lines, start["line"] - 1)
        finding = {"rule": rule, "file": file, "line": start["line"], "severity": "error"}
        if scope:
            finding["variable"], finding["context"] = scope
        else:
            finding["context"] = context_id("source-v1", [line.strip() for line in matched])
        findings.append(finding)
    return {"new_errors": counts["ERROR"], "new_warnings": counts["WARNING"], "findings": findings,
            "summary": f"{counts['ERROR']} new errors, {counts['WARNING']} new warnings"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("scanner", choices=("trufflehog", "semgrep"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    convert = {"trufflehog": trufflehog, "semgrep": semgrep}[args.scanner]
    try:
        evidence = convert(args.source)
    except (IndexError, KeyError, OSError, TypeError, ValueError):
        # Scanner diagnostics may contain matches. Emit a fixed message.
        args.output.write_text(json.dumps({"status": "fail", "summary": "invalid or incomplete scanner output"}))
        return 1
    evidence["evidence_version"] = 1
    evidence["status"] = "warn" if evidence["findings"] else "pass"
    args.output.write_text(json.dumps(evidence, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
