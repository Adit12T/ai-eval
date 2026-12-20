"""Run suites: setup -> health -> cases x trials -> checks -> judge -> summary."""
from __future__ import annotations

import platform
import re
import shlex
import subprocess
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import __version__
from .adapters import make_adapter
from .checks import is_abstain, run_check
from .judge import Judge
from .result import Result
from .stats import pass_at_k, pass_hat_k, percentile, wilson
from .suite import Case, Suite

TASK_KEYS = ("message", "question", "prompt", "tool", "method")


def _task_text(case: Case) -> str:
    for k in TASK_KEYS:
        if case.input.get(k):
            return str(case.input[k]) + (f"\nArguments: {case.input.get('arguments')}" if k == "tool" else "")
    return case.judge.get("task", str(case.input)) if case.judge else str(case.input)


def _git_sha(path: Path) -> str | None:
    try:
        p = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=path, capture_output=True, text=True, timeout=10)
        return p.stdout.strip() or None if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None



_SIZE = re.compile(r"[:\-_](\d+(?:\.\d+)?)([bm])\b", re.I)


def is_small_model(name: str) -> bool:
    """True for judge models of about 3B parameters or fewer (from the tag, e.g. ollama:llama3.2:3b)."""
    m = _SIZE.search(name or "")
    return bool(m) and (m.group(2).lower() == "m" or float(m.group(1)) <= 4)


def run_steps(steps: list[dict], base_dir: Path, log) -> str | None:
    """Setup/teardown steps: `- run: "mvn -q compile"` (optional cwd, timeout), `- http: {method, url, json}`,
    `- wait_for: {url, timeout}` (poll until the URL answers), `- write`, `- delete` or `- sleep: 2`. `{suite_dir}` is replaced with the suite folder's absolute path."""
    from .adapters.base import render
    for step in steps:
        step = render(step, {"suite_dir": str(base_dir.resolve())})
        if "run" in step:
            cmd, cwd = step["run"], (base_dir / step.get("cwd", ".")).resolve()
            log(f"  setup: {cmd if isinstance(cmd, str) else ' '.join(cmd)}")
            if not cwd.is_dir():
                return f"setup directory {cwd} does not exist"
            p = subprocess.run(cmd, shell=isinstance(cmd, str), cwd=cwd, capture_output=True, text=True,
                               timeout=float(step.get("timeout", 600)))
            if p.returncode != 0 and not step.get("ignore_errors"):
                return f"setup step failed ({p.returncode}): {cmd}\n{(p.stderr or p.stdout)[-1500:]}"
        elif "http" in step:
            h = step["http"]
            try:
                headers = {k: v for k, v in (h.get("headers") or {}).items()
                           if str(v).strip() not in ("", "Bearer")}   # unset tokens leave no empty header
                r = httpx.request(h.get("method", "GET"), h["url"], json=h.get("json"),
                                  headers=headers, timeout=float(h.get("timeout", 300)))
                if r.status_code >= 400 and not step.get("ignore_errors"):
                    return f"setup request {h['url']} returned {r.status_code}: {r.text[:300]}"
            except httpx.HTTPError as exc:
                if not step.get("ignore_errors"):
                    return f"setup request {h['url']} failed: {exc}"
        elif "sleep" in step:
            time.sleep(float(step["sleep"]))
        elif "wait_for" in step:   # - wait_for: {url: http://127.0.0.1:8100/healthz, timeout: 30}
            w = step["wait_for"] if isinstance(step["wait_for"], dict) else {"url": step["wait_for"]}
            deadline = time.monotonic() + float(w.get("timeout", 30))
            while True:
                try:
                    if httpx.get(w["url"], timeout=2).status_code < 500:
                        break
                except httpx.HTTPError:
                    pass
                if time.monotonic() > deadline:
                    return f"{w['url']} did not answer within {w.get('timeout', 30)} s"
                time.sleep(0.3)
        elif "write" in step:      # - write: {path: work/file.md, content: "..."}
            target = (base_dir / step["write"]["path"]).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(step["write"].get("content", ""), encoding="utf-8")
        elif "delete" in step:     # - delete: work/file.md
            (base_dir / step["delete"]).resolve().unlink(missing_ok=True)
    return None


class Runner:
    def __init__(self, judge_config: dict | None = None, use_judge: bool = True, cache_dir: Path | None = None,
                 trials: int | None = None, log=print, case_filter=None, tag_filter=None):
        self.judge_override = judge_config or {}
        self.use_judge = use_judge
        self.cache_dir = cache_dir
        self.trials_override = trials
        self.log = log
        self.case_filter = case_filter
        self.tag_filter = tag_filter

    def _selected(self, case: Case) -> bool:
        if self.case_filter and not any(f in case.id for f in self.case_filter):
            return False
        if self.tag_filter and not set(self.tag_filter) & set(case.tags):
            return False
        return True

    def run_suite(self, suite: Suite) -> dict:
        started = datetime.now(timezone.utc)
        self.log(f"\n▶ {suite.name}  ({len(suite.cases)} cases)  {suite.path}")
        judge_cfg = {**suite.judge, **self.judge_override}
        judge = Judge(judge_cfg, self.cache_dir / "judge" if self.cache_dir else None) \
            if self.use_judge and judge_cfg.get("enabled", True) else None
        project_dir = suite.base_dir / suite.target.get("project_dir", suite.target.get("cwd", "."))
        manifest = {
            "suite": suite.name, "suite_file": str(suite.path), "dataset_hash": suite.dataset_hash,
            "started": started.isoformat(timespec="seconds"), "aieval_version": __version__,
            "python": platform.python_version(), "target_type": suite.target["type"],
            "target_model": suite.target.get("model"), "project_git_sha": _git_sha(project_dir) if project_dir.is_dir() else None,
            "judge_models": judge.models if judge else None,
        }
        out = {"suite": suite.name, "description": suite.description, "manifest": manifest,
               "status": "ok", "cases": [], "warnings": []}
        if judge and suite.target.get("model") and any(suite.target["model"] in m for m in judge.models):
            out["warnings"].append("Judge model is the same as the model under test: expect self-preference bias. "
                                   "Use a judge from a different model family.")
        small = [m for m in (judge.models if judge else []) if is_small_model(m)]
        if small:
            out["warnings"].append(
                f"Small judge model ({', '.join(small)}): a 3B judge failed 1 in 3 answers a person had "
                "checked as correct. Calibrate it (aieval label / calibrate) before trusting its verdicts.")

        err = run_steps(suite.setup, suite.base_dir, self.log)
        if err:
            out.update(status="error", reason=err)
            lines = [x for x in err.splitlines() if x.strip()]
            self.log(f"  ✗ setup failed: {lines[0]}" + (f"\n    {lines[-1]}" if len(lines) > 1 else ""))
            return self._finish(out, suite)
        adapter = make_adapter(suite.target, suite.base_dir)
        reason = adapter.health()
        if reason:
            out.update(status="skipped", reason=reason)
            self.log(f"  ⏭ skipped: {reason}")
            adapter.close()
            return self._finish(out, suite)

        previous: dict[str, Result] = {}
        try:
            for case in suite.cases:
                if not self._selected(case):
                    continue
                if case.skip:
                    out["cases"].append({"id": case.id, "status": "skipped", "reason": case.skip, "tags": case.tags,
                                         "gate": case.gate, "labels": case.labels})
                    continue
                out["cases"].append(self._run_case(case, suite, adapter, judge, previous))
        finally:
            adapter.close()
            run_steps(suite.teardown, suite.base_dir, self.log)
        return self._finish(out, suite)

    def _run_case(self, case: Case, suite: Suite, adapter, judge, previous) -> dict:
        n = self.trials_override or case.trials
        trials, metrics = [], defaultdict(list)
        for t in range(n):
            ctx = {"case_id": case.id, "trial": t, "previous": previous, "base_dir": str(suite.base_dir)}
            err = run_steps(case.before, suite.base_dir, lambda _m: None) if case.before else None
            if err:
                res = Result(error=f"before-step failed: {err}")
                checks = [{"check": "before", "passed": False, "detail": err[:300]}]
                passed = False
            else:
                res, checks, passed = self._attempt(case, adapter, ctx)
                if not passed and case.eventually:
                    # Poll until the checks pass (e.g. a changed file becomes searchable), and record how long it took.
                    deadline = time.monotonic() + float(case.eventually.get("timeout_s", 30))
                    t_start = time.monotonic()
                    while not passed and time.monotonic() < deadline:
                        time.sleep(float(case.eventually.get("interval_s", 2)))
                        ctx["metrics"] = {}
                        res, checks, passed = self._attempt(case, adapter, ctx)
                    if passed:
                        ctx.setdefault("metrics", {})["seconds_until_pass"] = time.monotonic() - t_start
                elif passed and case.eventually:
                    ctx.setdefault("metrics", {})["seconds_until_pass"] = 0.0
            verdict = None
            if judge and case.judge and (passed or case.judge.get("always")):
                verdict = judge.grade(_task_text(case), res, case.judge, case.reference)
                if verdict["verdict"] == "ERROR":
                    if case.judge.get("required") or suite.judge.get("required"):
                        passed = False
                else:
                    passed = passed and verdict["verdict"] == "PASS"
            for k, v in (ctx.get("metrics") or {}).items():
                metrics[k].append(v)
            trials.append({"passed": passed, "checks": checks, "judge": verdict, "abstained": is_abstain(res),
                           "result": res.to_dict()})
            previous[case.id] = res
        c = sum(t["passed"] for t in trials)
        reducer = case.labels.get("reducer") or ("all" if case.gate == "hard" else suite.thresholds.get("case_reducer", "majority"))
        ok = c == n if reducer == "all" else (c > 0 if reducer == "any" else c * 2 > n)
        needs_review = any(t["judge"] and t["judge"]["verdict"] == "UNKNOWN" for t in trials)
        icon = "✓" if ok else ("?" if needs_review else "✗")
        first_fail = next((ch["detail"] for t in trials for ch in t["checks"] if not ch["passed"]), "")
        if not first_fail:
            first_fail = next((f"judge {t['judge']['verdict']}" for t in trials if t["judge"] and t["judge"]["verdict"] != "PASS"), "")
        self.log(f"  {icon} {case.id}" + (f"  [{c}/{n}]" if n > 1 else "") + (f"  — {first_fail[:110]}" if not ok else ""))
        return {
            "id": case.id, "status": "passed" if ok else "failed", "gate": case.gate, "tags": case.tags,
            "labels": case.labels, "trials_run": n, "trials_passed": c, "pass_rate": c / n,
            f"pass@{n}": pass_at_k(n, c, n), f"pass^{n}": pass_hat_k(n, c, n),
            "needs_review": needs_review, "metrics": {k: sum(v) / len(v) for k, v in metrics.items()},
            "latency_ms": [t["result"]["latency_ms"] for t in trials],
            "ttft_ms": [t["result"]["ttft_ms"] for t in trials if t["result"]["ttft_ms"] is not None],
            "abstained": any(t["abstained"] for t in trials), "trials": trials,
        }

    @staticmethod
    def _attempt(case: Case, adapter, ctx: dict):
        res = adapter.call(case.input, ctx)
        checks = [run_check(c, res, ctx) for c in case.checks]
        if res.error and not any("no_error" in c for c in case.checks):
            checks.insert(0, {"check": "transport", "passed": False, "detail": res.error})
        return res, checks, all(c["passed"] for c in checks)

    def _finish(self, out: dict, suite: Suite) -> dict:
        out["summary"] = summarize(out, suite.thresholds)
        out["manifest"]["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        s = out["summary"]
        if out["status"] == "ok":
            lo, hi = s["pass_rate_ci"]
            self.log(f"  = {s['passed']}/{s['total']} passed ({s['pass_rate']:.0%}, 95% CI {lo:.0%}–{hi:.0%})"
                     + (f", HARD GATE FAILURES: {len(s['hard_failures'])}" if s["hard_failures"] else "")
                     + ("" if s["thresholds_ok"] else f", thresholds failed: {s['threshold_failures']}"))
        return out


def _mean(values: list) -> float:
    return sum(values) / len(values)


def _reliability(multi: list) -> dict:
    """pass@k / pass^k over cases that ran more than one trial."""
    return {"mean_trial_pass_rate": _mean([c["pass_rate"] for c in multi]),
            "pass^k": _mean([c[f"pass^{c['trials_run']}"] for c in multi]),
            "pass@k": _mean([c[f"pass@{c['trials_run']}"] for c in multi]),
            "flaky_cases": [c["id"] for c in multi if 0 < c["trials_passed"] < c["trials_run"]]}


def _by_tag(cases: list) -> dict:
    counts = defaultdict(lambda: [0, 0])
    for c in cases:
        for t in c["tags"] or ["untagged"]:
            counts[t][1] += 1
            counts[t][0] += c["status"] == "passed"
    return {t: {"passed": p, "total": tot, "rate": p / tot} for t, (p, tot) in sorted(counts.items())}


def _metric_means(cases: list) -> dict:
    values = defaultdict(list)
    for c in cases:
        for k, v in c["metrics"].items():
            values[k].append(v)
    return {k: _mean(v) for k, v in sorted(values.items())}


def _abstention(labelled: list) -> dict:
    """Confusion matrix for answerable / unanswerable cases, plus the two error rates."""
    m = {"correct_answer": 0, "wrong_answer": 0, "false_abstention": 0, "correct_abstention": 0, "hallucination": 0}
    for c in labelled:
        if not c["labels"]["answerable"]:
            m["correct_abstention" if c["abstained"] else "hallucination"] += 1
        elif c["abstained"]:
            m["false_abstention"] += 1
        else:
            m["correct_answer" if c["status"] == "passed" else "wrong_answer"] += 1
    answerable = sum(1 for c in labelled if c["labels"]["answerable"])
    unanswerable = len(labelled) - answerable
    m["hallucination_rate"] = m["hallucination"] / unanswerable if unanswerable else 0.0
    m["false_abstention_rate"] = m["false_abstention"] / answerable if answerable else 0.0
    return m


def _robustness(cases: list, perturbed: list) -> dict:
    passed = {c["id"]: c["status"] == "passed" for c in cases}
    rob = defaultdict(lambda: [0, 0, 0])
    for c in perturbed:
        r = rob[c["labels"]["perturbation"]]
        r[0] += passed.get(c["labels"]["perturbation_of"], False)
        r[1] += c["status"] == "passed"
        r[2] += 1
    return {k: {"original_rate": a / t, "perturbed_rate": b / t, "delta": (b - a) / t, "cases": t}
            for k, (a, b, t) in rob.items()}


def _judge_summary(judged: list) -> dict:
    verdicts = [j["verdict"] for j in judged]
    summary = {k: verdicts.count(k) for k in ("PASS", "FAIL", "UNKNOWN", "ERROR")}
    agree = [j["juror_agreement"] for j in judged if "juror_agreement" in j]
    if agree:
        summary["juror_agreement"] = _mean(agree)
    return summary


def _threshold_failures(s: dict, th: dict) -> list[str]:
    fails = []
    abstention = s.get("abstention")
    if "pass_rate" in th and s["pass_rate"] < th["pass_rate"]:
        fails.append(f"pass_rate {s['pass_rate']:.2f} < {th['pass_rate']}")
    if "p95_latency_ms" in th and s["latency_ms"]["p95"] > th["p95_latency_ms"]:
        fails.append(f"p95 latency {s['latency_ms']['p95']:.0f} > {th['p95_latency_ms']}")
    if "p95_ttft_ms" in th and s["ttft_ms"] and s["ttft_ms"]["p95"] > th["p95_ttft_ms"]:
        fails.append(f"p95 TTFT {s['ttft_ms']['p95']:.0f} > {th['p95_ttft_ms']}")
    if "max_hallucination_rate" in th and abstention and abstention["hallucination_rate"] > th["max_hallucination_rate"]:
        fails.append(f"hallucination rate {abstention['hallucination_rate']:.2f} > {th['max_hallucination_rate']}")
    if "max_false_abstention_rate" in th and abstention and abstention["false_abstention_rate"] > th["max_false_abstention_rate"]:
        fails.append(f"false abstention rate {abstention['false_abstention_rate']:.2f} > {th['max_false_abstention_rate']}")
    for key, minimum in (th.get("metrics") or {}).items():
        if key in s["metrics"] and s["metrics"][key] < minimum:
            fails.append(f"{key} {s['metrics'][key]:.2f} < {minimum}")
    return fails


def summarize(out: dict, thresholds: dict) -> dict:
    cases = [c for c in out["cases"] if c["status"] in ("passed", "failed")]
    n, passed = len(cases), sum(c["status"] == "passed" for c in cases)
    lat = [x for c in cases for x in c["latency_ms"]]
    ttft = [x for c in cases for x in c["ttft_ms"]]
    s = {"total": n, "passed": passed, "failed": n - passed,
         "skipped": sum(c["status"] == "skipped" for c in out["cases"]),
         "pass_rate": passed / n if n else 0.0, "pass_rate_ci": list(wilson(passed, n)),
         "hard_failures": [c["id"] for c in cases if c["gate"] == "hard" and c["status"] == "failed"],
         "needs_review": [c["id"] for c in cases if c.get("needs_review")],
         "latency_ms": {"p50": percentile(lat, .5), "p95": percentile(lat, .95), "max": max(lat, default=0)},
         "ttft_ms": {"p50": percentile(ttft, .5), "p95": percentile(ttft, .95)} if ttft else None}

    multi = [c for c in cases if c["trials_run"] > 1]
    if multi:
        s["reliability"] = _reliability(multi)
    s["by_tag"] = _by_tag(cases)

    originals = [c for c in cases if not c["labels"].get("perturbation_of")]
    s["metrics"] = _metric_means(originals)
    tags = sorted({t for c in originals for t in c["tags"]})
    by_tag_metrics = {t: _metric_means([c for c in originals if t in c["tags"]]) for t in tags}
    s["metrics_by_tag"] = {t: m for t, m in by_tag_metrics.items() if m}

    labelled = [c for c in originals if "answerable" in c["labels"]]
    if labelled:
        s["abstention"] = _abstention(labelled)
    perturbed = [c for c in cases if c["labels"].get("perturbation_of")]
    if perturbed:
        s["robustness"] = _robustness(cases, perturbed)
    judged = [t["judge"] for c in cases for t in c["trials"] if t.get("judge")]
    if judged:
        s["judge"] = _judge_summary(judged)

    fails = _threshold_failures(s, thresholds or {})
    s["threshold_failures"] = fails
    s["thresholds_ok"] = not fails
    s["gate_ok"] = out["status"] != "error" and not s["hard_failures"] and not fails
    return s


def shell_split(cmd: str) -> list[str]:
    return shlex.split(cmd)
