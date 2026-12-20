"""Command line: `aieval run`, `list`, `validate`, `label`, `calibrate`, `power`."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .report import compare, write_all
from .runner import Runner
from .stats import cases_needed, cohen_kappa
from .suite import SuiteError, load_suite


def _suite_paths(patterns: list[str]) -> list[Path]:
    paths = []
    for p in patterns or ["suites/*.yaml"]:
        matched = sorted(glob.glob(p)) or ([p] if Path(p).exists() else [])
        paths += [Path(m) for m in matched]
    if not paths:
        raise SuiteError(f"no suite files match {patterns or ['suites/*.yaml']}")
    return paths


def cmd_run(a) -> int:
    suites = [load_suite(p) for p in _suite_paths(a.suites)]
    judge_cfg = {"models": a.judge} if a.judge else {}
    cache = None if a.no_cache else Path(a.cache_dir)
    runner = Runner(judge_cfg, use_judge=not a.no_judge, cache_dir=cache, trials=a.trials,
                    case_filter=a.case, tag_filter=a.tag)
    started = datetime.now(timezone.utc)
    run = {"version": __version__, "started": started.isoformat(timespec="seconds"),
           "suites": [runner.run_suite(s) for s in suites]}

    baseline_path = Path(a.baseline) if a.baseline else None
    if baseline_path and baseline_path.exists():
        run["comparison"] = compare(run, json.loads(baseline_path.read_text()), a.tolerance)
    elif baseline_path:
        print(f"\n(no baseline at {baseline_path} yet; use --save-baseline to create one)")

    regressed = [n for n, c in (run.get("comparison") or {}).items() if c["regressed"]]
    errored = [s["suite"] for s in run["suites"] if s["status"] == "error"]
    skipped = [s["suite"] for s in run["suites"] if s["status"] == "skipped"]
    gate_fail = [s["suite"] for s in run["suites"] if s["status"] == "ok" and not s["summary"]["gate_ok"]]
    review = [c for s in run["suites"] if s["status"] == "ok" for c in s["summary"]["needs_review"]]
    run["gate_ok"] = not (regressed or errored or gate_fail or (a.strict and skipped) or (a.fail_on_review and review))

    stem = a.name or "run-" + started.strftime("%Y%m%d-%H%M%S")
    paths = write_all(run, Path(a.out), stem)
    write_all(run, Path(a.out), "latest")
    if a.save_baseline:
        target = Path(a.save_baseline)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(run, indent=2, default=str))
        print(f"Saved baseline: {target}")

    print("\n" + "─" * 60)
    for label, items in (("Regressions vs baseline", regressed), ("Suites with errors", errored),
                         ("Suites failing their gate", gate_fail), ("Skipped (target not reachable)", skipped),
                         ("Cases needing human review", review)):
        if items:
            print(f"{label}: {', '.join(items)}")
    print(f"Result: {'PASS' if run['gate_ok'] else 'FAIL'}   report: {paths['html']}")
    return 0 if run["gate_ok"] else 1


def cmd_list(a) -> int:
    for p in _suite_paths(a.suites):
        s = load_suite(p)
        hard = sum(c.gate == "hard" for c in s.cases)
        print(f"{s.name:<22} {s.target['type']:<10} {len(s.cases):>4} cases ({hard} hard)  {p}")
        if a.verbose:
            for c in s.cases:
                print(f"    {c.id:<48} {c.gate:<4} {' '.join(c.tags)}")
    return 0


def cmd_validate(a) -> int:
    from .checks import REGISTRY
    bad = 0
    for p in _suite_paths(a.suites):
        try:
            s = load_suite(p)
            for c in s.cases:
                for chk in c.checks:
                    name = next(iter(chk)) if isinstance(chk, dict) and len(chk) == 1 else None
                    if name not in REGISTRY:
                        raise SuiteError(f"case '{c.id}': unknown check {chk!r}")
            print(f"ok   {p}  ({len(s.cases)} cases, dataset {s.dataset_hash})")
        except (SuiteError, ValueError, KeyError) as exc:
            bad += 1
            print(f"FAIL {p}: {exc}")
    return 1 if bad else 0


def _judged_trials(run: dict):
    for s in run["suites"]:
        for c in s["cases"]:
            for i, t in enumerate(c.get("trials", [])):
                if t.get("judge") and t["judge"]["verdict"] in ("PASS", "FAIL", "UNKNOWN"):
                    yield f"{s['suite']}/{c['id']}/{i}", c, t


def cmd_rejudge(a) -> int:
    """Grade the stored outputs of an earlier run with another judge, without running the agents again.

    Use it to calibrate a judge (then `aieval calibrate`) or to compare judges on the same answers. A case
    id with a `~suffix` (for example a hand-made wrong answer `port~wrong-number`) is judged with the spec
    of the base case, so control answers can be added to a results file for calibration.
    """
    from .judge import Judge
    from .result import Result
    from .runner import _task_text

    run = json.loads(Path(a.results).read_text())
    judge = Judge({"models": a.judge, "timeout": a.timeout})
    graded = 0
    for s in run["suites"]:
        suite_file = a.suite or s.get("manifest", {}).get("suite_file")
        try:
            suite = load_suite(suite_file)
        except (OSError, SuiteError, TypeError) as exc:
            print(f"skip {s['suite']}: cannot load its suite file ({exc})")
            continue
        cases = {c.id: c for c in suite.cases}
        for c in s["cases"]:
            case = cases.get(c["id"].split("~")[0])
            if case is None or not case.judge:
                continue
            for t in c.get("trials", []):
                if not t.get("result") or (a.only_errors and (t.get("judge") or {}).get("verdict") != "ERROR"):
                    continue
                fields = {k: v for k, v in t["result"].items() if k in Result.__dataclass_fields__}
                t["judge"] = judge.grade(_task_text(case), Result(**fields), case.judge, case.reference)
                graded += 1
                print(f"  {t['judge']['verdict']:7} {s['suite']}/{c['id']}")
        s.setdefault("manifest", {})["judge_models"] = judge.models
    out = Path(a.out or Path(a.results).with_name(Path(a.results).stem + "-rejudged.json"))
    out.write_text(json.dumps(run, indent=2))
    print(f"Graded {graded} outputs with {', '.join(judge.models)}. Wrote {out}")
    return 0 if graded else 1


def cmd_label(a) -> int:
    """Grade judged outputs yourself (p = pass, f = fail, s = skip, q = quit). Labels go to a JSONL file."""
    run = json.loads(Path(a.results).read_text())
    out = Path(a.labels)
    done = {json.loads(line)["key"] for line in out.read_text().splitlines() if line.strip()} if out.exists() else set()
    with out.open("a", encoding="utf-8") as f:
        for key, case, trial in _judged_trials(run):
            if key in done:
                continue
            print("\n" + "=" * 70 + f"\n{key}\n" + "-" * 70)
            print(json.dumps(case.get("labels") or {}), "\nOUTPUT:\n" + trial["result"]["text"][:3000])
            ans = input("\nYour verdict [p]ass / [f]ail / [s]kip / [q]uit: ").strip().lower()
            if ans == "q":
                break
            if ans in ("p", "f"):
                note = input("Short critique (optional): ").strip()
                f.write(json.dumps({"key": key, "label": "PASS" if ans == "p" else "FAIL", "critique": note}) + "\n")
                f.flush()
    print(f"Labels saved to {out}")
    return 0


def cmd_calibrate(a) -> int:
    """Agreement between the judge and your labels: Cohen's kappa, TPR, TNR."""
    run = json.loads(Path(a.results).read_text())
    labels = {json.loads(line)["key"]: json.loads(line)["label"]
              for line in Path(a.labels).read_text().splitlines() if line.strip()}
    human, judge, unknown = [], [], 0
    for key, _case, trial in _judged_trials(run):
        if key in labels:
            v = trial["judge"]["verdict"]
            if v == "UNKNOWN":
                unknown += 1
                continue
            human.append(labels[key])
            judge.append(v)
    if not human:
        print("No overlap between labels and judged trials.")
        return 1
    tp = sum(h == "PASS" and j == "PASS" for h, j in zip(human, judge))
    tn = sum(h == "FAIL" and j == "FAIL" for h, j in zip(human, judge))
    pos, neg = human.count("PASS"), human.count("FAIL")
    kappa = cohen_kappa(human, judge)
    print(f"Labelled outputs compared: {len(human)} (judge said UNKNOWN on {unknown} more)")
    print(f"Raw agreement:  {sum(h == j for h, j in zip(human, judge)) / len(human):.2f}")
    print(f"Cohen's kappa:  {kappa:.2f}   (≥ 0.7 is a reasonable bar before a judge gates releases)")
    print(f"TPR (judge passes what you pass): {tp / pos:.2f}" if pos else "TPR: n/a (no PASS labels)")
    print(f"TNR (judge fails what you fail):  {tn / neg:.2f}" if neg else "TNR: n/a (no FAIL labels)")
    if len(human) < 50:
        print("Note: fewer than 50 labels, so treat these numbers as rough.")
    return 0 if kappa >= a.min_kappa else 1


def cmd_power(a) -> int:
    n = cases_needed(a.rate, a.drop, a.power)
    print(f"To detect a {a.drop:.0%} drop from a {a.rate:.0%} pass rate with {a.power:.0%} power (α=0.05) "
          f"you need about {n} cases per run (unpaired estimate; paired runs on the same cases need fewer).")
    return 0


def cmd_publish(a) -> int:
    from .publish import publish
    url = a.url or os.environ.get("SUPABASE_DB_URL")
    if not url:
        print("error: set SUPABASE_DB_URL (or pass --url) to publish", file=sys.stderr)
        return 2
    ids = publish(a.results, url)
    print(f"Published {len(ids)} suite run(s): ids {ids}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="aieval", description="Evaluate AI apps, RAG systems, agents and MCP servers.")
    p.add_argument("--version", action="version", version=f"ai-eval {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run suites and write reports")
    r.add_argument("suites", nargs="*", help="suite files or globs (default: suites/*.yaml)")
    r.add_argument("--tag", action="append", help="only cases with this tag (repeatable)")
    r.add_argument("--case", action="append", help="only cases whose id contains this text (repeatable)")
    r.add_argument("--trials", type=int, help="override trials per case")
    r.add_argument("--judge", action="append", help="judge model, e.g. ollama:qwen2.5:7b (repeat for a jury)")
    r.add_argument("--no-judge", action="store_true", help="deterministic checks only")
    r.add_argument("--baseline", help="compare against this run JSON (paired McNemar + bootstrap CI)")
    r.add_argument("--save-baseline", help="also save this run as a baseline file")
    r.add_argument("--tolerance", type=float, default=0.0, help="allowed drop in pass rate before it counts as a regression")
    r.add_argument("--strict", action="store_true", help="fail when a suite is skipped because its target is down")
    r.add_argument("--fail-on-review", action="store_true", help="fail when the judge returns UNKNOWN")
    r.add_argument("--out", default="reports", help="report directory")
    r.add_argument("--name", help="report file stem")
    r.add_argument("--cache-dir", default=".aieval-cache")
    r.add_argument("--no-cache", action="store_true", help="do not reuse cached judge verdicts")
    r.set_defaults(fn=cmd_run)

    li = sub.add_parser("list", help="list suites and cases")
    li.add_argument("suites", nargs="*")
    li.add_argument("-v", "--verbose", action="store_true")
    li.set_defaults(fn=cmd_list)

    v = sub.add_parser("validate", help="check suite files without running them")
    v.add_argument("suites", nargs="*")
    v.set_defaults(fn=cmd_validate)

    lb = sub.add_parser("label", help="grade judged outputs yourself, for judge calibration")
    lb.add_argument("results")
    lb.add_argument("--labels", default="labels.jsonl")
    lb.set_defaults(fn=cmd_label)

    rj = sub.add_parser("rejudge", help="grade the stored outputs of a run with another judge")
    rj.add_argument("results")
    rj.add_argument("--judge", action="append", required=True, help="judge model (repeat for a jury)")
    rj.add_argument("--suite", help="suite file, if the path in the results file no longer works")
    rj.add_argument("--out", help="output file (default: <results>-rejudged.json)")
    rj.add_argument("--timeout", type=float, default=180, help="seconds per judge call (CPU-only 8B: try 600)")
    rj.add_argument("--only-errors", action="store_true", help="grade again only the outputs whose verdict was ERROR")
    rj.set_defaults(fn=cmd_rejudge)

    ca = sub.add_parser("calibrate", help="measure judge agreement with your labels")
    ca.add_argument("results")
    ca.add_argument("--labels", default="labels.jsonl")
    ca.add_argument("--min-kappa", type=float, default=0.7)
    ca.set_defaults(fn=cmd_calibrate)

    pw = sub.add_parser("power", help="how many cases you need to detect a given drop")
    pw.add_argument("--rate", type=float, default=0.85)
    pw.add_argument("--drop", type=float, default=0.10)
    pw.add_argument("--power", type=float, default=0.8)
    pw.set_defaults(fn=cmd_power)

    pu = sub.add_parser("publish", help="store a run report in Postgres / Supabase (needs SUPABASE_DB_URL)")
    pu.add_argument("results", nargs="?", default="reports/latest.json")
    pu.add_argument("--url", help="Postgres connection string (default: SUPABASE_DB_URL)")
    pu.set_defaults(fn=cmd_publish)

    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except (SuiteError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
