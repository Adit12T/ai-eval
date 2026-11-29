"""Publish a run report to Postgres (Supabase), so results build up as history instead of one-off files.

    SUPABASE_DB_URL=postgresql://... aieval publish reports/latest.json

Writes one `eval_runs` row per suite and one `eval_case_results` row per case, in a single transaction.
Schema: `supabase/migrations/` in this repository. Reading is public through the Data API (RLS select
policy); writing needs the direct connection string, which only CI holds.
"""
import json
import os
from statistics import mean


def ci_context(env: dict) -> dict:
    """Where the run came from, from GitHub Actions variables when present."""
    run_url = None
    if env.get("GITHUB_RUN_ID"):
        run_url = (f"{env.get('GITHUB_SERVER_URL', 'https://github.com')}/{env.get('GITHUB_REPOSITORY')}"
                   f"/actions/runs/{env['GITHUB_RUN_ID']}")
    return {"repository": env.get("GITHUB_REPOSITORY", "local"), "git_ref": env.get("GITHUB_REF_NAME"),
            "commit_sha": env.get("GITHUB_SHA"), "ci_run_url": run_url}


def rows(report: dict, context: dict) -> list[tuple[dict, list[dict]]]:
    """(run row, case rows) per suite. Suites that did not run (target down) are left out."""
    out = []
    for suite in report["suites"]:
        s = suite.get("summary") or {}
        if not s.get("total"):
            continue
        run = {**context, "suite": suite["suite"], "total": s["total"], "passed": s["passed"],
               "pass_rate": round(s["pass_rate"], 4), "gate_ok": bool(s.get("gate_ok")),
               "hard_failures": s.get("hard_failures", []),
               "dataset_hash": (suite.get("manifest") or {}).get("dataset_hash"),
               "summary": {k: s.get(k) for k in ("pass_rate_ci", "metrics", "latency_ms", "threshold_failures")}}
        cases = []
        for c in suite["cases"]:
            failed = [ch.get("detail", ch.get("check", "")) for t in c.get("trials", [])
                      for ch in t.get("checks", []) if not ch.get("passed")]
            cases.append({"case_id": c["id"], "status": c["status"], "gate": c.get("gate", "soft"),
                          "tags": c.get("tags", []), "detail": "; ".join(dict.fromkeys(failed))[:500] or None,
                          "latency_ms": mean(c["latency_ms"]) if c.get("latency_ms") else None,
                          "metrics": c.get("metrics", {})})
        out.append((run, cases))
    return out


RUN_SQL = """insert into public.eval_runs (suite, repository, git_ref, commit_sha, ci_run_url, total, passed, pass_rate,
                                     gate_ok, hard_failures, dataset_hash, summary)
             values (%(suite)s, %(repository)s, %(git_ref)s, %(commit_sha)s, %(ci_run_url)s, %(total)s, %(passed)s,
                     %(pass_rate)s, %(gate_ok)s, %(hard_failures)s, %(dataset_hash)s, %(summary)s::jsonb)
             returning id"""
CASE_SQL = """insert into public.eval_case_results (run_id, case_id, status, gate, tags, detail, latency_ms, metrics)
              values (%(run_id)s, %(case_id)s, %(status)s, %(gate)s, %(tags)s, %(detail)s, %(latency_ms)s,
                      %(metrics)s::jsonb)"""


def publish(report_path: str, url: str, env: dict | None = None, connect=None) -> list[int]:
    """Inserts the report; returns the new run ids."""
    with open(report_path, encoding="utf-8") as f:
        report = json.load(f)
    if connect is None:
        import psycopg  # optional: pip install "ai-eval[publish]"
        connect = lambda: psycopg.connect(url, prepare_threshold=None)  # noqa: E731
    ids = []
    conn = connect()
    try:
        with conn.cursor() as cur:
            for run, cases in rows(report, ci_context(env if env is not None else dict(os.environ))):
                cur.execute(RUN_SQL, {**run, "summary": json.dumps(run["summary"])})
                run_id = cur.fetchone()[0]
                cur.executemany(CASE_SQL, [{**c, "run_id": run_id, "metrics": json.dumps(c["metrics"])} for c in cases])
                ids.append(run_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return ids
