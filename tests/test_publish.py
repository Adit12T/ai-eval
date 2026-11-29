"""Publishing reports. Row mapping always runs; the database test runs when PGVECTOR_TEST_URL or
AIEVAL_TEST_DB_URL points at a scratch Postgres (the migration is applied in a throwaway schema-free way:
tables are created, used and dropped)."""
import json
import os
from pathlib import Path

import pytest

from aieval.publish import ci_context, publish, rows

URL = os.environ.get("AIEVAL_TEST_DB_URL")
MIGRATION = Path(__file__).resolve().parent.parent / "supabase" / "migrations" / "20261129000000_eval_results.sql"

REPORT = {"suites": [
    {"suite": "edi-agent", "manifest": {"dataset_hash": "abc"},
     "summary": {"total": 2, "passed": 1, "pass_rate": 0.5, "gate_ok": False, "hard_failures": ["b"],
                 "pass_rate_ci": [0.1, 0.9], "metrics": {"recall": 1.0}, "latency_ms": {"p50": 3}},
     "cases": [{"id": "a", "status": "passed", "gate": "soft", "tags": ["x"], "latency_ms": [2, 4], "metrics": {},
                "trials": [{"checks": [{"check": "contains", "passed": True, "detail": "all found"}]}]},
               {"id": "b", "status": "failed", "gate": "hard", "tags": [], "latency_ms": [], "metrics": {"f1": 0.0},
                "trials": [{"checks": [{"check": "contains", "passed": False, "detail": "missing: ['X']"}]},
                           {"checks": [{"check": "contains", "passed": False, "detail": "missing: ['X']"}]}]}]},
    {"suite": "mcp-server", "summary": {"total": 0}, "cases": []},   # target was down: not published
]}


def test_rows_map_suites_and_cases():
    (run, cases), = rows(REPORT, {"repository": "Adit12T/ai-eval", "git_ref": "main", "commit_sha": "s",
                                  "ci_run_url": None})
    assert run["suite"] == "edi-agent" and run["pass_rate"] == 0.5 and run["gate_ok"] is False
    assert run["dataset_hash"] == "abc" and run["summary"]["metrics"] == {"recall": 1.0}
    assert cases[0]["latency_ms"] == 3 and cases[0]["detail"] is None
    assert cases[1]["detail"] == "missing: ['X']"   # repeated failures are listed once


def test_ci_context_builds_the_run_link():
    ctx = ci_context({"GITHUB_REPOSITORY": "Adit12T/ai-eval", "GITHUB_RUN_ID": "42", "GITHUB_SHA": "abc"})
    assert ctx["ci_run_url"] == "https://github.com/Adit12T/ai-eval/actions/runs/42"
    assert ci_context({})["repository"] == "local"


@pytest.mark.skipif(not URL, reason="set AIEVAL_TEST_DB_URL to a scratch Postgres")
def test_publish_against_postgres(tmp_path):
    import psycopg
    conn = psycopg.connect(URL, autocommit=True)
    for role in ("anon", "authenticated"):
        conn.execute(f"do $$ begin create role {role}; exception when duplicate_object then null; end $$")
    conn.execute("drop view if exists public.eval_latest; drop table if exists public.eval_case_results, public.eval_runs")
    conn.execute(MIGRATION.read_text())
    try:
        path = tmp_path / "latest.json"
        path.write_text(json.dumps(REPORT))
        conn.close()  # one connection at a time (also works with single-connection test servers)
        ids = publish(str(path), URL, env={"GITHUB_REPOSITORY": "Adit12T/ai-eval"},
                      connect=lambda: psycopg.connect(URL))
        conn = psycopg.connect(URL, autocommit=True)
        assert len(ids) == 1
        assert conn.execute("select suite, passed, gate_ok from public.eval_latest").fetchall() == [("edi-agent", 1, False)]
        assert conn.execute("select case_id, status from public.eval_case_results order by case_id").fetchall() == \
            [("a", "passed"), ("b", "failed")]
    finally:
        conn.execute("drop view if exists public.eval_latest; drop table if exists public.eval_case_results, public.eval_runs")
        conn.close()
