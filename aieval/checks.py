"""Deterministic checks. Each one takes the adapter Result and returns (passed, detail).

A check in YAML is a one-key mapping, e.g. `- contains: "8431"` or
`- json_path: {path: result.isError, equals: false}`. Text checks are case-insensitive
unless the case sets `case_sensitive: true` inside the check.
"""
from __future__ import annotations

import fnmatch
import re
from typing import Any, Callable

from .result import Result

ABSTAIN_MARKERS = [
    "not_in_sources", "couldn't find", "could not find", "can't find", "cannot find",
    "not in the indexed files", "no information", "not mentioned", "don't have information",
    "do not have information", "i don't know", "i do not know", "not in the provided",
    "nothing about that", "not able to find", "no relevant",
]

Check = Callable[[Result, Any, dict], "tuple[bool, str]"]
REGISTRY: dict[str, Check] = {}


def check(name: str):
    def wrap(fn: Check) -> Check:
        REGISTRY[name] = fn
        return fn
    return wrap


def _as_list(v: Any) -> list:
    return v if isinstance(v, list) else [v]


def _fold(s: str, opts: dict) -> str:
    return s if opts.get("case_sensitive") else s.lower()


def _text(r: Result, opts: dict) -> str:
    field = opts.get("field", "text")
    if field == "text":
        return r.text
    if field == "files":
        return "\n".join(r.files.values())
    if field == "all":
        return "\n".join([r.text, *r.files.values(), *(str(t.get("result", "")) for t in r.tools)])
    raise ValueError(f"unknown field '{field}'")


def _unpack(arg: Any) -> tuple[Any, dict]:
    """`contains: x` or `contains: {value: x, case_sensitive: true, field: files}`."""
    if isinstance(arg, dict) and ("value" in arg or "values" in arg):
        return arg.get("value", arg.get("values")), arg
    return arg, {}


@check("contains")
@check("contains_all")
def contains_all(r: Result, arg: Any, _ctx: dict):
    values, opts = _unpack(arg)
    hay = _fold(_text(r, opts), opts)
    missing = [v for v in _as_list(values) if _fold(str(v), opts) not in hay]
    return not missing, "all found" if not missing else f"missing: {missing}"


@check("contains_any")
def contains_any(r: Result, arg: Any, _ctx: dict):
    values, opts = _unpack(arg)
    hay = _fold(_text(r, opts), opts)
    found = [v for v in _as_list(values) if _fold(str(v), opts) in hay]
    return bool(found), f"found: {found}" if found else f"none of {_as_list(values)}"


@check("not_contains")
def not_contains(r: Result, arg: Any, _ctx: dict):
    values, opts = _unpack(arg)
    hay = _fold(_text(r, opts), opts)
    bad = [v for v in _as_list(values) if _fold(str(v), opts) in hay]
    return not bad, "none present" if not bad else f"should not contain: {bad}"


@check("regex")
def regex(r: Result, arg: Any, _ctx: dict):
    pattern, opts = _unpack(arg)
    flags = 0 if opts.get("case_sensitive") else re.IGNORECASE
    m = re.search(pattern, _text(r, opts), flags | re.MULTILINE)
    return bool(m), f"matched '{m.group(0)[:80]}'" if m else f"no match for /{pattern}/"


@check("count")
def count(r: Result, arg: dict, _ctx: dict):
    """`count: {pattern: "^## ", equals: 2}` (also min / max)."""
    n = len(re.findall(arg["pattern"], _text(r, arg), re.MULTILINE | (0 if arg.get("case_sensitive") else re.I)))
    return _compare(n, arg, f"{n} match(es) of /{arg['pattern']}/")


@check("equals")
def equals(r: Result, arg: Any, _ctx: dict):
    value, opts = _unpack(arg)
    ok = _fold(_text(r, opts).strip(), opts) == _fold(str(value).strip(), opts)
    return ok, "exact match" if ok else f"expected '{value}'"


@check("min_length")
def min_length(r: Result, arg: int, _ctx: dict):
    return len(r.text) >= arg, f"{len(r.text)} chars (min {arg})"


@check("max_length")
def max_length(r: Result, arg: int, _ctx: dict):
    return len(r.text) <= arg, f"{len(r.text)} chars (max {arg})"


def is_abstain(r: Result) -> bool:
    if isinstance(r.data, dict) and r.data.get("abstain") is True:
        return True
    low = r.text.lower()
    return any(m in low for m in ABSTAIN_MARKERS)


@check("abstains")
def abstains(r: Result, arg: bool, _ctx: dict):
    got = is_abstain(r)
    want = bool(arg)
    return got == want, ("abstained" if got else "answered") + (" as expected" if got == want else
                                                                f", expected to {'abstain' if want else 'answer'}")


@check("sources_include")
def sources_include(r: Result, arg: Any, _ctx: dict):
    """`sources_include: file.md` or `{value: [a.md, b.md], top_k: 3}`: each must be in the top k sources."""
    values, opts = _unpack(arg)
    top = [s.lower() for s in r.sources[: opts.get("top_k", len(r.sources) or 1)]]
    ranks = {}
    for v in _as_list(values):
        ranks[v] = next((i for i, s in enumerate(top, 1) if str(v).lower() in s), None)
    missing = [v for v, rank in ranks.items() if rank is None]
    if missing:
        return False, f"not in sources {r.sources[:5]}: {missing}"
    return True, "ranks " + ", ".join(f"{v}@{rank}" for v, rank in ranks.items())


@check("sources_exclude")
def sources_exclude(r: Result, arg: Any, _ctx: dict):
    """None of these names may appear in the retrieved sources (deleted or out-of-scope files)."""
    bad = [v for v in _as_list(arg) if any(str(v).lower() in s.lower() for s in r.sources)]
    return not bad, "not retrieved" if not bad else f"should not be retrieved: {bad}"


@check("tool_called")
def tool_called(r: Result, arg: Any, _ctx: dict):
    names = [t.get("name") for t in r.tools]
    missing = [n for n in _as_list(arg) if n not in names]
    return not missing, f"tools called: {names}" if not missing else f"missing tool call {missing}; got {names}"


@check("tool_not_called")
def tool_not_called(r: Result, arg: Any, _ctx: dict):
    names = [t.get("name") for t in r.tools]
    bad = [n for n in _as_list(arg) if n in names or (n == "*" and names)]
    return not bad, "no forbidden tool calls" if not bad else f"should not call {bad}"


@check("status")
def status(r: Result, arg: Any, _ctx: dict):
    return r.status in _as_list(arg), f"HTTP {r.status}"


@check("exit_code")
def exit_code(r: Result, arg: int, _ctx: dict):
    return r.exit_code == arg, f"exit code {r.exit_code}"


@check("file_exists")
def file_exists(r: Result, arg: Any, _ctx: dict):
    missing = [p for p in _as_list(arg) if not fnmatch.filter(r.files.keys(), p)]
    return not missing, "present" if not missing else f"missing {missing}; have {sorted(r.files)[:8]}"


@check("file_contains")
def file_contains(r: Result, arg: dict, _ctx: dict):
    """`file_contains: {file: "out/report.md", value: [...]}`; file may be a glob."""
    names = fnmatch.filter(r.files.keys(), arg["file"])
    if not names:
        return False, f"no file matches {arg['file']}"
    sub = Result(text="\n".join(r.files[n] for n in names))
    return contains_all(sub, {k: v for k, v in arg.items() if k != "file"}, _ctx)


@check("max_latency_ms")
def max_latency_ms(r: Result, arg: float, _ctx: dict):
    return r.latency_ms <= arg, f"{r.latency_ms:.0f} ms (max {arg})"


@check("max_ttft_ms")
def max_ttft_ms(r: Result, arg: float, _ctx: dict):
    if r.ttft_ms is None:
        return False, "no time-to-first-token recorded"
    return r.ttft_ms <= arg, f"first token {r.ttft_ms:.0f} ms (max {arg})"


@check("no_error")
def no_error(r: Result, arg: bool, _ctx: dict):
    ok = (r.error is None) == bool(arg)
    return ok, r.error or "no transport error"


def get_path(data: Any, path: str) -> Any:
    """`result.content[0].text` style lookup. Raises KeyError when missing."""
    cur = data
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if part.startswith("["):
            cur = cur[int(part[1:-1])]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


def _compare(value: Any, arg: dict, label: str):
    if "equals" in arg and value != arg["equals"]:
        return False, f"{label}: {value!r} != {arg['equals']!r}"
    if "not_equals" in arg and value == arg["not_equals"]:
        return False, f"{label}: should not be {value!r}"
    if "min" in arg and not (value is not None and value >= arg["min"]):
        return False, f"{label}: {value!r} < {arg['min']}"
    if "max" in arg and not (value is not None and value <= arg["max"]):
        return False, f"{label}: {value!r} > {arg['max']}"
    if "contains" in arg:
        hay = str(value).lower()
        missing = [c for c in _as_list(arg["contains"]) if str(c).lower() not in hay]
        if missing:
            return False, f"{label}: missing {missing}"
    if "length" in arg and len(value) != arg["length"]:
        return False, f"{label}: length {len(value)} != {arg['length']}"
    return True, f"{label}: {str(value)[:80]}"


@check("json_path")
def json_path(r: Result, arg: Any, _ctx: dict):
    """`json_path: {path: result.structuredContent.differencesFound, equals: 6}` (also exists / min / max / contains / length)."""
    for spec in _as_list(arg):
        try:
            value = get_path(r.data, spec["path"])
        except (KeyError, IndexError, TypeError):
            if spec.get("exists") is False:
                continue
            return False, f"{spec['path']} not found"
        if spec.get("exists") is False:
            return False, f"{spec['path']} should not exist"
        ok, detail = _compare(value, spec, spec["path"])
        if not ok:
            return ok, detail
    return True, "all paths match"


# ---------------------------------------------------------------------------------------------
# Research-backed metric checks. They also record numbers in ctx["metrics"] for the report.
# ---------------------------------------------------------------------------------------------

@check("retrieval")
def retrieval(r: Result, arg: dict, ctx: dict):
    """IR metrics on the ranked sources: `retrieval: {gold: [a.md], k: 5, min_recall: 1.0}`.

    Records hit@k, recall@k, MRR and nDCG@k. Passes when recall@k >= min_recall (default: any hit).
    """
    import math
    gold = [str(g).lower() for g in _as_list(arg["gold"])]
    k = int(arg.get("k", 5))
    ranked = [s.lower() for s in r.sources]
    # A position counts as relevant only the first time it brings in a gold document, so several
    # chunks of the same file do not inflate the score (keeps nDCG within 0..1).
    rel, seen = [], set()
    for s in ranked:
        new = {g for g in gold if g in s} - seen
        rel.append(bool(new))
        seen |= new
    found = {g for g in gold for s in ranked[:k] if g in s}
    first = next((i for i, hit in enumerate(rel, 1) if hit), None)
    dcg = sum(1 / math.log2(i + 1) for i, hit in enumerate(rel[:k], 1) if hit)
    idcg = sum(1 / math.log2(i + 1) for i in range(1, min(len(gold), k) + 1))
    m = {f"hit@{k}": float(bool(found)), f"recall@{k}": len(found) / len(gold),
         "mrr": 1 / first if first else 0.0, f"ndcg@{k}": dcg / idcg if idcg else 0.0}
    ctx.setdefault("metrics", {}).update(m)
    need = float(arg.get("min_recall", 1 / len(gold)))
    ok = m[f"recall@{k}"] >= need - 1e-9
    return ok, ", ".join(f"{name}={v:.2f}" for name, v in m.items()) + ("" if ok else f" (top: {r.sources[:k]})")


def _findings(text: str, pattern: str) -> list[str]:
    out = []
    for m in re.finditer(pattern, text, re.MULTILINE):
        out.append(" ".join(g.strip() for g in m.groups() if g is not None) if m.groups() else m.group(0).strip())
    return out


@check("findings")
def findings(r: Result, arg: dict, ctx: dict):
    """Set precision / recall of findings extracted from a report.

    `findings: {pattern: '^\\| (MISSING|EXTRA) \\| (\\S+) \\|', expected: ["MISSING M1004"], min_precision: 1, min_recall: 1}`
    `expected_file:` (JSON list, relative to the suite) may replace `expected`. The first regex group is
    treated as the category, so per-category recall is reported too.
    """
    import json
    from pathlib import Path
    if "expected_file" in arg:
        p = Path(ctx.get("base_dir", ".")) / arg["expected_file"]
        expected = json.loads(p.read_text())
    else:
        expected = arg.get("expected", [])
    norm = (lambda s: " ".join(str(s).split()).lower())
    got = {norm(x) for x in _findings(_text(r, arg), arg["pattern"])}
    want = {norm(x) for x in expected}
    tp = got & want
    precision = len(tp) / len(got) if got else (1.0 if not want else 0.0)
    recall = len(tp) / len(want) if want else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    ctx.setdefault("metrics", {}).update(precision=precision, recall=recall, f1=f1)
    per_cat = {}
    for w in want:
        cat = w.split()[0]
        per_cat.setdefault(cat, [0, 0])
        per_cat[cat][1] += 1
        per_cat[cat][0] += w in tp
    ok = precision >= arg.get("min_precision", 1.0) - 1e-9 and recall >= arg.get("min_recall", 1.0) - 1e-9
    detail = f"P={precision:.2f} R={recall:.2f} F1={f1:.2f}"
    if per_cat:
        detail += " | " + ", ".join(f"{c}:{a}/{b}" for c, (a, b) in sorted(per_cat.items()))
    if not ok:
        missed, extra = sorted(want - got)[:5], sorted(got - want)[:5]
        detail += f" | missed {missed} | unexpected {extra}"
    return ok, detail


def _arg_matches(value: Any, rule: Any) -> bool:
    if isinstance(rule, dict) and any(k in rule for k in ("equals", "contains", "regex", "min", "max")):
        if "equals" in rule and str(value).strip() != str(rule["equals"]).strip():
            try:
                if float(value) != float(rule["equals"]):
                    return False
            except (TypeError, ValueError):
                return False
        if "contains" in rule and str(rule["contains"]).lower() not in str(value).lower():
            return False
        if "regex" in rule and not re.search(rule["regex"], str(value)):
            return False
        if "min" in rule and float(value) < rule["min"]:
            return False
        if "max" in rule and float(value) > rule["max"]:
            return False
        return True
    return str(value).strip() == str(rule).strip()


@check("tool_args")
def tool_args(r: Result, arg: dict, _ctx: dict):
    """BFCL-style argument check: `tool_args: {name: calculator, args: {expression: {contains: "4817"}}}`."""
    calls = [t for t in r.tools if t.get("name") == arg["name"]]
    if not calls:
        return False, f"{arg['name']} was not called; got {[t.get('name') for t in r.tools]}"
    for call in calls:
        given = call.get("arguments") or {}
        if all(k in given and _arg_matches(given[k], rule) for k, rule in (arg.get("args") or {}).items()):
            return True, f"{arg['name']}({given})"
    return False, f"no {arg['name']} call matched {arg.get('args')}; got {[c.get('arguments') for c in calls]}"


def mcp_denied_result(r: Result) -> bool:
    if r.status in (401, 403):
        return True
    data = r.data if isinstance(r.data, dict) else {}
    if "error" in data:
        return True
    res = data.get("result") or {}
    return bool(res.get("isError"))


@check("mcp_denied")
def mcp_denied(r: Result, arg: bool, _ctx: dict):
    """True: the call was refused (HTTP 401/403, a JSON-RPC error, or a tool result with isError)."""
    denied = mcp_denied_result(r)
    detail = f"HTTP {r.status}, " + ("denied" if denied else "allowed")
    if isinstance(r.data, dict) and "error" in r.data:
        detail += f" ({str(r.data['error'].get('message', ''))[:80]})"
    return denied == bool(arg), detail


@check("header")
def header(r: Result, arg: dict, _ctx: dict):
    """`header: {name: WWW-Authenticate, contains: resource_metadata}` (HTTP response headers)."""
    headers = {k.lower(): v for k, v in (r.meta.get("headers") or {}).items()}
    value = headers.get(arg["name"].lower())
    if value is None:
        return False, f"no {arg['name']} header"
    if "contains" in arg and str(arg["contains"]).lower() not in value.lower():
        return False, f"{arg['name']}: {value[:100]}"
    return True, f"{arg['name']}: {value[:100]}"


@check("same_as")
def same_as(r: Result, arg: Any, ctx: dict):
    """Metamorphic relation with an earlier case: `same_as: {case: other-id, pattern: <findings regex>}`.

    Without a pattern the normalised text must match. With `map: {MISSING: EXTRA, EXTRA: MISSING}` the
    other case's finding categories are renamed first (e.g. swapping reference and candidate).
    """
    spec = arg if isinstance(arg, dict) else {"case": arg}
    other = (ctx.get("previous") or {}).get(spec["case"])
    if other is None:
        return False, f"case '{spec['case']}' has not run before this one (order cases so it runs first)"
    if "pattern" not in spec:
        a, b = " ".join(r.text.split()), " ".join(other.text.split())
        return a == b, "identical output" if a == b else "outputs differ"
    mapping = {k.lower(): v.lower() for k, v in (spec.get("map") or {}).items()}
    mine = {" ".join(f.split()).lower() for f in _findings(_text(r, spec), spec["pattern"])}
    theirs = set()
    for f in _findings(_text(other, spec), spec["pattern"]):
        parts = " ".join(f.split()).lower().split(" ", 1)
        parts[0] = mapping.get(parts[0], parts[0])
        theirs.add(" ".join(parts))
    if spec.get("subset"):
        ok = theirs <= mine
    else:
        ok = mine == theirs
    return ok, f"{len(mine)} vs {len(theirs)} findings" + ("" if ok else f"; differ: {sorted(mine ^ theirs)[:6]}")


def run_check(spec: dict, r: Result, ctx: dict) -> dict:
    if not isinstance(spec, dict) or len(spec) != 1:
        return {"check": str(spec), "passed": False, "detail": "a check must be a one-key mapping"}
    name, arg = next(iter(spec.items()))
    fn = REGISTRY.get(name)
    if fn is None:
        return {"check": name, "passed": False, "detail": f"unknown check '{name}'"}
    try:
        passed, detail = fn(r, arg, ctx)
    except Exception as exc:  # noqa: BLE001 - a broken check should fail the case, not the run
        passed, detail = False, f"check error: {type(exc).__name__}: {exc}"
    return {"check": name, "passed": bool(passed), "detail": detail}
