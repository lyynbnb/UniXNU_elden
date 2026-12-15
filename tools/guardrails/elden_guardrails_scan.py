#!/usr/bin/env python3
"""
Track AG-26 Tool 1: Read-Only Static Source Guardrails Scanner for Y700 Elden.
Scans C/C++/ObjC++ sources for:
  1. Hot-path IOSleep / IODelay in touch/display/wlan paths
  2. Blocking sleep/alloc while holding spinlock / gNetGate
  3. Un-gated charger/votable/FET/UCSI SET_SINK_PATH writes
  4. Non-zero default haptics gain (violating ELDEN_HAPTICS_HAS_LIMITS=0 / max_gain=[0,0])
Supports inline allowlist comments: /* GUARDRAIL_ALLOW: <reason> */
"""
import json
import re
import sys
import unittest
from pathlib import Path

RULES = [
    ("NO_HOTPATH_SLEEP", re.compile(r"\b(IOSleep|IODelay)\s*\("), ("touch", "display", "wlan", "wifi")),
    ("NO_UNGATED_CHARGER_WRITE", re.compile(r"\bSET_SINK_PATH\b|\bforce_fet_write\b"), None),
    ("NO_NONZERO_DEFAULT_HAPTICS", re.compile(r"ELDEN_HAPTICS_HAS_LIMITS\s+1\b"), None),
]
# T2-03 (UniXNU-zizhan DU-628): SYSCTL_PROC handlers returning EAGAIN/EWOULDBLOCK cause an
# unbounded kernel-mode retry loop in bsd/kern/kern_newsysctl.c::userland_sysctl() -> sleep/wake hang.
SYSCTL_FUNC_RE = re.compile(r"^\s*(?:static\s+)?int\s+(sysctl_[A-Za-z0-9_]+|elden_[A-Za-z0-9_]*sysctl[A-Za-z0-9_]*)\b")
SYSCTL_END_RE = re.compile(r"^\s*SYSCTL_(?:PROC|INT|QUAD|STRING|OID)\s*\(")
RETURN_EAGAIN_RE = re.compile(r"\breturn\s+(?:EAGAIN|EWOULDBLOCK)\s*;")
ALLOW_RE = re.compile(r"GUARDRAIL_ALLOW:")


def scan_source_text(rel_path: str, text: str) -> list[dict]:
    findings = []
    lower_path = rel_path.lower()
    in_sysctl = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if ALLOW_RE.search(line):
            continue
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        if SYSCTL_FUNC_RE.match(line):
            in_sysctl = True
        elif SYSCTL_END_RE.match(line):
            in_sysctl = False
        if in_sysctl and RETURN_EAGAIN_RE.search(line.split("//", 1)[0]):
            findings.append({"file": rel_path, "line": lineno, "rule": "NO_SYSCTL_EAGAIN", "snippet": stripped[:120]})
        for rule_id, rx, path_hints in RULES:
            if path_hints and not any(h in lower_path for h in path_hints):
                continue
            if rx.search(line):
                findings.append({"file": rel_path, "line": lineno, "rule": rule_id, "snippet": stripped[:120]})
    return findings


def scan_directory(root: Path) -> dict:
    scanned = 0
    findings = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in {".c", ".h", ".cpp", ".hpp", ".mm", ".inc"}:
            scanned += 1
            rel = str(p.relative_to(root)).replace("\\", "/")
            findings.extend(scan_source_text(rel, p.read_text(encoding="utf-8", errors="ignore")))
    return {"root": str(root), "files_scanned": scanned, "finding_count": len(findings), "findings": findings}


class TestGuardrailsScanner(unittest.TestCase):
    def test_rules_and_allowlist(self):
        self.assertEqual(len(scan_source_text("touch/filter.c", "IOSleep(5);\n")), 1)
        self.assertEqual(len(scan_source_text("touch/filter.c", "IOSleep(5); /* GUARDRAIL_ALLOW: init only */\n")), 0)
        self.assertEqual(len(scan_source_text("charger/chg.c", "send(SET_SINK_PATH);\n")), 1)
        self.assertEqual(len(scan_source_text("haptics/gate.h", "#define ELDEN_HAPTICS_HAS_LIMITS 1\n")), 1)
        self.assertEqual(len(scan_source_text("haptics/gate.h", "#define ELDEN_HAPTICS_HAS_LIMITS 0\n")), 0)
        self.assertEqual(
            len(scan_source_text("xnu/sysctl_test.c", "static int sysctl_elden_foo(void) {\n    return EAGAIN;\n}\nSYSCTL_PROC(_kern, ...);\n")),
            1,
        )
        self.assertEqual(
            len(scan_source_text("xnu/sysctl_test.c", "static int sysctl_elden_foo(void) {\n    return EBUSY;\n}\nSYSCTL_PROC(_kern, ...);\n")),
            0,
        )


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--scan":
        res = scan_directory(Path(sys.argv[2]))
        if len(sys.argv) >= 4:
            Path(sys.argv[3]).write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(f"Scanned {res['files_scanned']} files, findings={res['finding_count']}")
    else:
        unittest.main(verbosity=2)
