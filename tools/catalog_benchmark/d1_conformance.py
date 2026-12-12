#!/usr/bin/env python3
"""M2 conformance runner: SQLite prototype now, D1 when authorized.

Targets:
  --target sqlite     run the local prototype suites and FTS5 availability
  --target d1-local   apply migrations to the local D1 emulator via wrangler
  --target d1-remote  apply migrations to the disposable D1 database via wrangler

D1 targets are BLOCKED in this environment (no wrangler, no Cloudflare
credentials). The script never prints tokens or account IDs.

Usage:
  python d1_conformance.py --target sqlite --repo /src --out /tmp/conformance.json
  python d1_conformance.py --target d1-remote --repo /src --database oumijia-edz-m2-validation-20261212
"""
import argparse
import json
import shutil
import subprocess
import sys
import sqlite3
import tempfile
from pathlib import Path


def run(cmd, cwd=None):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return {"cmd": " ".join(cmd[:3]) + (" ..." if len(cmd) > 3 else ""), "returncode": proc.returncode,
            "tail": (proc.stdout + proc.stderr).strip().splitlines()[-8:]}


def sqlite_target(repo, out):
    report = {"target": "sqlite", "evidence": "SQLite prototype only (NOT Cloudflare D1)", "checks": {}}
    for pattern in ("test_catalog_contract_v03.py", "test_version_policy.py"):
        report["checks"][pattern] = run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern], cwd=repo)
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE f USING fts5(x)")
        report["checks"]["fts5_available"] = {"returncode": 0, "tail": ["FTS5 available"]}
    except sqlite3.Error as exc:
        report["checks"]["fts5_available"] = {"returncode": 1, "tail": [type(exc).__name__ + ": " + str(exc)]}
    finally:
        db.close()
    Path(out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


D1_CHECKS = [
    ("R1_fractional_component_rejected",
     "INSERT INTO client_versions VALUES('1.5.0.0.0',1.5,0,0,0)", "error"),
    ("R1_boundary_max_accepted",
     "INSERT INTO client_versions VALUES('2147483647.0.0.0',2147483647,0,0,0)", "ok"),
    ("R7_delta_cohort_fk_present",
     "SELECT count(*) FROM pragma_foreign_key_list('catalog_delta_batches') WHERE \"table\"='catalog_schema_cohorts'", "positive"),
    ("R8_reversed_cohort_range_rejected",
     "INSERT INTO catalog_schema_cohorts VALUES(91,'c91','2.0.0.0','0.8.0.8',1,1,'2026-12-12')", "error"),
    ("fts5_available", "CREATE VIRTUAL TABLE fts_probe USING fts5(x)", "ok"),
]


def d1_target(repo, database, remote, out):
    report = {"target": "d1-remote" if remote else "d1-local", "database": database, "checks": {}}
    wrangler = shutil.which("wrangler") or shutil.which("npx")
    if not wrangler:
        report["status"] = "BLOCKED"
        report["reason"] = "wrangler is not installed; no Cloudflare credentials in this environment"
        Path(out).write_text(json.dumps(report, indent=1), encoding="utf-8")
        return report
    flag = "--remote" if remote else "--local"
    report["checks"]["migrations_apply"] = run(["npx", "wrangler", "d1", "migrations", "apply", database, flag, "--migrations-dir", "migrations/d1"], cwd=repo)
    for name, sql, expect in D1_CHECKS:
        result = run(["npx", "wrangler", "d1", "execute", database, flag, "--json", "--command", sql], cwd=repo)
        result["expected"] = expect
        report["checks"][name] = result
    Path(out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, choices=["sqlite", "d1-local", "d1-remote"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--database", default="oumijia-edz-m2-validation-20261212")
    ap.add_argument("--out", default="conformance.json")
    args = ap.parse_args()
    if args.target == "sqlite":
        report = sqlite_target(args.repo, args.out)
    else:
        report = d1_target(args.repo, args.database, args.target == "d1-remote", args.out)
    print(json.dumps(report, indent=1)[:4000])
    if report.get("status") == "BLOCKED":
        sys.exit(0)


if __name__ == "__main__":
    main()
