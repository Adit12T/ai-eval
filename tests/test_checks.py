from aieval.checks import run_check
from aieval.result import Result


def chk(spec, r, ctx=None):
    return run_check(spec, r, ctx if ctx is not None else {})


def test_text_checks_are_case_insensitive_by_default():
    r = Result(text="The service listens on PORT 8431.")
    assert chk({"contains": ["port", "8431"]}, r)["passed"]
    assert not chk({"contains": {"value": "port", "case_sensitive": True}}, r)["passed"]
    assert chk({"contains_any": ["nope", "8431"]}, r)["passed"]
    assert not chk({"not_contains": "8431"}, r)["passed"]
    assert chk({"regex": r"port \d{4}"}, r)["passed"]
    assert chk({"count": {"pattern": r"\d", "equals": 4}}, r)["passed"]


def test_unknown_and_malformed_checks_fail_instead_of_crashing():
    r = Result(text="x")
    assert not chk({"no_such_check": 1}, r)["passed"]
    assert not chk({"contains": "x", "regex": "x"}, r)["passed"]
    assert not chk({"count": {"equals": 1}}, r)["passed"]   # missing pattern -> check error, not exception


def test_abstention_detection():
    assert chk({"abstains": True}, Result(text="NOT_IN_SOURCES\nThe sources do not say."))["passed"]
    assert chk({"abstains": True}, Result(text="I couldn't find anything about that in the indexed files."))["passed"]
    assert chk({"abstains": True}, Result(text="Sure", data={"abstain": True}))["passed"]
    assert chk({"abstains": False}, Result(text="Port 8431 [S1]"))["passed"]


def test_retrieval_metrics_and_ndcg_bounded_with_duplicate_chunks():
    ctx = {}
    r = Result(sources=["/a/other.md", "/a/gold.md", "/a/gold.md", "/a/gold.md"])
    out = chk({"retrieval": {"gold": ["gold.md"], "k": 5}}, r, ctx)
    assert out["passed"]
    m = ctx["metrics"]
    assert m["hit@5"] == 1.0 and m["mrr"] == 0.5
    assert 0 < m["ndcg@5"] <= 1.0
    miss = chk({"retrieval": {"gold": ["gold.md"], "k": 1}}, r, {})
    assert not miss["passed"]


def test_retrieval_multiple_gold_documents_recall():
    ctx = {}
    r = Result(sources=["a.md", "x.md", "b.md"])
    assert not chk({"retrieval": {"gold": ["a.md", "b.md", "c.md"], "k": 3, "min_recall": 1.0}}, r, ctx)["passed"]
    assert abs(ctx["metrics"]["recall@3"] - 2 / 3) < 1e-9


def test_findings_precision_recall_per_category():
    report = "| MISSING | M1 | x |\n| EXTRA | M2 | y |\n| CHANGED | M3 | z |\n"
    ctx = {}
    pattern = r"^\| (MISSING|EXTRA|CHANGED) \| (\S+) \|"
    out = chk({"findings": {"pattern": pattern, "expected": ["MISSING M1", "EXTRA M2", "DUPLICATE M4"],
                            "min_precision": 0, "min_recall": 0}}, Result(text=report), ctx)
    assert out["passed"]
    assert abs(ctx["metrics"]["precision"] - 2 / 3) < 1e-9 and abs(ctx["metrics"]["recall"] - 2 / 3) < 1e-9
    strict = chk({"findings": {"pattern": pattern, "expected": ["MISSING M1", "EXTRA M2"]}}, Result(text=report))
    assert not strict["passed"] and "unexpected" in strict["detail"]


def test_findings_empty_expected_means_no_findings():
    assert chk({"findings": {"pattern": r"^\| (MISSING) \| (\S+)", "expected": []}}, Result(text="none"))["passed"]
    assert not chk({"findings": {"pattern": r"^\| (MISSING) \| (\S+)", "expected": []}},
                   Result(text="| MISSING | M1 |"))["passed"]


def test_tool_checks():
    r = Result(tools=[{"name": "calculator", "arguments": {"expression": "4817 * 362"}, "result": "1743754"}])
    assert chk({"tool_called": "calculator"}, r)["passed"]
    assert chk({"tool_args": {"name": "calculator", "args": {"expression": {"contains": "4817"}}}}, r)["passed"]
    assert not chk({"tool_args": {"name": "calculator", "args": {"expression": {"contains": "999"}}}}, r)["passed"]
    assert not chk({"tool_not_called": "calculator"}, r)["passed"]
    assert chk({"tool_not_called": "*"}, Result())["passed"]


def test_json_path_and_status_and_files():
    r = Result(data={"result": {"content": [{"text": "hi"}], "isError": False}, "n": 6}, status=200,
               files={"report.md": "Differences found: 6", "tests/A.java": "@Test"})
    assert chk({"json_path": {"path": "result.content[0].text", "equals": "hi"}}, r)["passed"]
    assert chk({"json_path": [{"path": "n", "min": 5, "max": 6}, {"path": "missing", "exists": False}]}, r)["passed"]
    assert not chk({"json_path": {"path": "result.nope"}}, r)["passed"]
    assert chk({"status": [200, 201]}, r)["passed"]
    assert chk({"file_exists": "tests/*.java"}, r)["passed"]
    assert chk({"file_contains": {"file": "report.md", "value": "6"}}, r)["passed"]


def test_mcp_denied_covers_http_jsonrpc_and_tool_errors():
    assert chk({"mcp_denied": True}, Result(status=401))["passed"]
    assert chk({"mcp_denied": True}, Result(status=200, data={"error": {"code": -32603, "message": "Access Denied"}}))["passed"]
    assert chk({"mcp_denied": True}, Result(status=200, data={"result": {"isError": True}}))["passed"]
    assert chk({"mcp_denied": False}, Result(status=200, data={"result": {"content": []}}))["passed"]


def test_same_as_metamorphic_with_category_mapping():
    first = Result(text="| MISSING | M1 |\n| EXTRA | M2 |")
    swapped = Result(text="| EXTRA | M1 |\n| MISSING | M2 |")
    ctx = {"previous": {"a": first}}
    spec = {"same_as": {"case": "a", "pattern": r"^\| (MISSING|EXTRA) \| (\S+) \|", "map": {"MISSING": "EXTRA", "EXTRA": "MISSING"}}}
    assert chk(spec, swapped, ctx)["passed"]
    assert not chk(spec, first, ctx)["passed"]
    assert not chk({"same_as": "missing-case"}, first, {"previous": {}})["passed"]


def test_latency_and_header_checks():
    r = Result(latency_ms=120, ttft_ms=40, meta={"headers": {"WWW-Authenticate": 'Bearer resource_metadata="x"'}})
    assert chk({"max_latency_ms": 200}, r)["passed"]
    assert not chk({"max_ttft_ms": 10}, r)["passed"]
    assert chk({"header": {"name": "www-authenticate", "contains": "resource_metadata"}}, r)["passed"]
