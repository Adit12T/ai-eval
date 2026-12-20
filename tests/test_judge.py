import json

from aieval.judge import Judge, build_prompt
from aieval.result import Result
from tests.conftest import Reply


def judge_server(http_server, verdicts_by_model: dict, calls: list):
    def h(method, path, headers, body):
        req = json.loads(body)
        calls.append(req)
        n = req["messages"][1]["content"].count("\n", req["messages"][1]["content"].index("CRITERIA:"))
        v = verdicts_by_model[req["model"]]
        if v == "garbage":
            return Reply(body={"choices": [{"message": {"content": "I think it is fine"}}]})
        crit = [{"criterion": f"c{i}", "evidence": "q", "reasoning": "r", "verdict": v[i] if isinstance(v, list) else v}
                for i in range(n)]
        return Reply(body={"choices": [{"message": {"content": json.dumps({"criteria": crit})}}]})
    return http_server(h)


def test_prompt_contains_reference_sources_tools_and_criteria():
    r = Result(text="Port 8431 [S1]", meta={"source_previews": ["The service listens on port 8431."]},
               tools=[{"name": "calculator", "arguments": {"e": "1+1"}, "result": "2"}])
    p = build_prompt("Which port?", r, {"criteria": ["States the port."], "builtin": ["faithful"]}, "8431")
    for part in ("TASK", "REFERENCE", "SOURCES", "TOOL CALLS", "OUTPUT", "1. States the port.", "2. Every factual claim"):
        assert part in p


def test_single_judge_pass_and_fail(http_server):
    calls = []
    url = judge_server(http_server, {"good": "PASS", "bad": ["PASS", "FAIL"]}, calls)
    r = Result(text="answer")
    ok = Judge({"models": ["ollama:good"], "url": url + "/v1"}).grade("t", r, {"criteria": ["a", "b"]}, None)
    assert ok["verdict"] == "PASS" and calls[0]["temperature"] == 0
    bad = Judge({"models": ["ollama:bad"], "url": url + "/v1"}).grade("t", r, {"criteria": ["a", "b"]}, None)
    assert bad["verdict"] == "FAIL"


def test_jury_majority_and_tie_goes_to_unknown(http_server):
    calls = []
    url = judge_server(http_server, {"j1": "PASS", "j2": "PASS", "j3": "FAIL", "j4": "FAIL"}, calls)
    r = Result(text="answer")
    maj = Judge({"models": ["ollama:j1", "ollama:j2", "ollama:j3"], "url": url + "/v1"}).grade("t", r, {"rubric": "x"}, None)
    assert maj["verdict"] == "PASS" and maj["criteria"][0]["votes"] == {"PASS": 2, "FAIL": 1}
    assert abs(maj["juror_agreement"]) < 1e-9
    tie = Judge({"models": ["ollama:j1", "ollama:j3"], "url": url + "/v1"}).grade("t", r, {"rubric": "x"}, None)
    assert tie["verdict"] == "UNKNOWN"


def test_cache_avoids_repeat_calls(http_server, tmp_path):
    calls = []
    url = judge_server(http_server, {"good": "PASS"}, calls)
    j = Judge({"models": ["ollama:good"], "url": url + "/v1"}, cache_dir=tmp_path)
    for _ in range(3):
        assert j.grade("t", Result(text="same"), {"rubric": "x"}, None)["verdict"] == "PASS"
    assert len(calls) == 1


def test_malformed_judge_output_and_unreachable_judge_give_error(http_server):
    calls = []
    url = judge_server(http_server, {"bad": "garbage"}, calls)
    out = Judge({"models": ["ollama:bad"], "url": url + "/v1"}).grade("t", Result(text="a"), {"rubric": "x"}, None)
    assert out["verdict"] == "ERROR" and len(calls) == 2           # one retry
    down = Judge({"models": ["ollama:m"], "url": "http://127.0.0.1:9/v1", "timeout": 2}).grade("t", Result(), {"rubric": "x"}, None)
    assert down["verdict"] == "ERROR"
    assert Judge({"models": ["weird:m"]}).grade("t", Result(), {"rubric": "x"}, None)["verdict"] == "ERROR"


def test_one_criterion_split_into_several_claims_is_merged(http_server):
    def h(method, path, headers, body):
        crit = [{"criterion": "claim 1", "evidence": "", "reasoning": "", "verdict": "PASS"},
                {"criterion": "claim 2", "evidence": "", "reasoning": "", "verdict": "FAIL"}]
        return Reply(body={"choices": [{"message": {"content": json.dumps({"criteria": crit})}}]})
    url = http_server(h)
    out = Judge({"models": ["ollama:m"], "url": url + "/v1"}).grade("t", Result(text="a"), {"rubric": "x"}, None)
    assert out["verdict"] == "FAIL"
