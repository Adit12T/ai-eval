"""The CLI end to end: run a suite, write every report, gate on hard failures, compare with a baseline."""
import json
import sys
import textwrap
import xml.etree.ElementTree as ET

from aieval.cli import main
from tests.conftest import Reply


def make_suite(tmp_path, answer_file, extra=""):
    agent = tmp_path / "agent.py"
    agent.write_text(textwrap.dedent(f"""
        import json, pathlib, sys
        answers = json.loads(pathlib.Path({str(answer_file)!r}).read_text())
        q = sys.argv[1]
        print(answers.get(q, "no idea"))
    """))
    cases = "\n".join(
        f"  - {{id: q{i}, input: {{args: [q{i}]}}, checks: [{{contains: ans{i}}}], labels: {{cluster: g{i % 3}}}}}"
        for i in range(30))
    (tmp_path / "s.yaml").write_text(textwrap.dedent(f"""
        name: demo
        target: {{type: command, cwd: ., command: ["{sys.executable}", agent.py]}}
        cases:
          - {{id: must-pass, input: {{args: [hard]}}, checks: [{{contains: ok}}], gate: hard}}
        {extra}
    """) + cases + "\n")
    return tmp_path / "s.yaml"


def run(tmp_path, *args):
    return main(["run", str(tmp_path / "s.yaml"), "--out", str(tmp_path / "reports"), "--no-cache", *args])


def test_reports_written_and_gate(tmp_path):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"hard": "ok", **{f"q{i}": f"ans{i}" for i in range(30)}}))
    make_suite(tmp_path, answers)
    assert run(tmp_path, "--save-baseline", str(tmp_path / "baseline.json")) == 0
    for ext in ("json", "md", "html", "junit.xml"):
        assert (tmp_path / "reports" / f"latest.{ext}").exists()
    data = json.loads((tmp_path / "reports" / "latest.json").read_text())
    s = data["suites"][0]
    assert s["summary"]["passed"] == 31 and s["manifest"]["dataset_hash"]
    ET.parse(tmp_path / "reports" / "latest.junit.xml")
    html = (tmp_path / "reports" / "latest.html").read_text()
    assert "<script>" in html and '"suite": "demo"' in html

    answers.write_text(json.dumps({"hard": "nope", **{f"q{i}": f"ans{i}" for i in range(30)}}))
    assert run(tmp_path) == 1            # hard-gate failure fails the run


def test_baseline_regression_detected_with_mcnemar(tmp_path):
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"hard": "ok", **{f"q{i}": f"ans{i}" for i in range(30)}}))
    make_suite(tmp_path, answers)
    assert run(tmp_path, "--save-baseline", str(tmp_path / "baseline.json")) == 0
    # 10 of 30 cases break: a real regression
    answers.write_text(json.dumps({"hard": "ok", **{f"q{i}": ("wrong" if i < 10 else f"ans{i}") for i in range(30)}}))
    assert run(tmp_path, "--baseline", str(tmp_path / "baseline.json")) == 1
    cmp = json.loads((tmp_path / "reports" / "latest.json").read_text())["comparison"]["demo"]
    assert cmp["regressed"] and len(cmp["newly_failing"]) == 10 and cmp["mcnemar_p"] < 0.01
    # one flaky case is not called a regression
    answers.write_text(json.dumps({"hard": "ok", **{f"q{i}": ("wrong" if i == 0 else f"ans{i}") for i in range(30)}}))
    run(tmp_path, "--baseline", str(tmp_path / "baseline.json"))
    cmp = json.loads((tmp_path / "reports" / "latest.json").read_text())["comparison"]["demo"]
    assert not cmp["regressed"] and cmp["newly_failing"] == ["q0"]


def test_trials_flaky_detection_and_pass_hat_k(tmp_path):
    counter = tmp_path / "n.txt"
    counter.write_text("0")
    agent = tmp_path / "flaky.py"
    agent.write_text(textwrap.dedent(f"""
        import pathlib
        p = pathlib.Path({str(counter)!r}); n = int(p.read_text()) + 1; p.write_text(str(n))
        print("ok" if n % 2 else "bad")
    """))
    (tmp_path / "s.yaml").write_text(textwrap.dedent(f"""
        name: flaky
        target: {{type: command, cwd: ., command: ["{sys.executable}", flaky.py]}}
        cases: [{{id: f, input: {{}}, checks: [{{contains: ok}}], trials: 4}}]
    """))
    run(tmp_path)
    s = json.loads((tmp_path / "reports" / "latest.json").read_text())["suites"][0]
    c = s["cases"][0]
    assert c["trials_passed"] == 2 and c["pass^4"] == 0.0 and c["pass@4"] == 1.0
    assert s["summary"]["reliability"]["flaky_cases"] == ["f"]


def test_judge_in_the_loop_and_calibration(tmp_path, http_server, monkeypatch):
    def judge(method, path, headers, body):
        req = json.loads(body)
        verdict = "PASS" if "GOOD" in req["messages"][1]["content"].split("OUTPUT", 1)[-1] else "FAIL"
        content = {"criteria": [{"criterion": "x", "evidence": "", "reasoning": "", "verdict": verdict}]}
        return Reply(body={"choices": [{"message": {"content": json.dumps(content)}}]})
    url = http_server(judge)
    monkeypatch.setenv("AIEVAL_JUDGE_URL", url + "/v1")
    agent = tmp_path / "a.py"
    agent.write_text("import sys; print(sys.argv[1])\n")
    (tmp_path / "s.yaml").write_text(textwrap.dedent(f"""
        name: judged
        target: {{type: command, cwd: ., command: ["{sys.executable}", a.py]}}
        judge: {{models: ["ollama:fake"]}}
        cases:
          - {{id: good, input: {{args: [GOOD answer]}}, checks: [{{min_length: 1}}], judge: {{rubric: "is good"}}}}
          - {{id: bad, input: {{args: [poor answer]}}, checks: [{{min_length: 1}}], judge: {{rubric: "is good"}}}}
    """))
    run(tmp_path)
    data = json.loads((tmp_path / "reports" / "latest.json").read_text())
    by = {c["id"]: c for c in data["suites"][0]["cases"]}
    assert by["good"]["status"] == "passed" and by["bad"]["status"] == "failed"
    assert data["suites"][0]["summary"]["judge"]["PASS"] == 1
    labels = tmp_path / "labels.jsonl"
    labels.write_text(json.dumps({"key": "judged/good/0", "label": "PASS"}) + "\n" +
                      json.dumps({"key": "judged/bad/0", "label": "FAIL"}) + "\n")
    assert main(["calibrate", str(tmp_path / "reports" / "latest.json"), "--labels", str(labels)]) == 0

    # rejudge: the stored answers are graded again without running the agent, and a hand-made control
    # answer (id with a ~suffix) is judged with its base case's spec
    data["suites"][0]["manifest"]["suite_file"] = str(tmp_path / "s.yaml")
    control = json.loads(json.dumps(by["good"]))
    control["id"] = "good~wrong"
    control["trials"][0]["result"]["text"] = "poor answer written by hand"
    data["suites"][0]["cases"].append(control)
    stored = tmp_path / "stored.json"
    stored.write_text(json.dumps(data))
    agent.write_text("raise SystemExit('the agent must not run again')\n")
    assert main(["rejudge", str(stored), "--judge", "ollama:other", "--out", str(tmp_path / "re.json")]) == 0
    re_run = json.loads((tmp_path / "re.json").read_text())
    verdicts = {c["id"]: c["trials"][0]["judge"]["verdict"] for c in re_run["suites"][0]["cases"]}
    assert verdicts == {"good": "PASS", "bad": "FAIL", "good~wrong": "FAIL"}
    assert re_run["suites"][0]["manifest"]["judge_models"] == ["ollama:other"]


def test_unreachable_target_is_skipped_not_failed(tmp_path):
    (tmp_path / "s.yaml").write_text(textwrap.dedent("""
        name: down
        target: {type: adigpt, url: "http://127.0.0.1:9"}
        cases: [{id: a, input: {message: hi}, checks: [{contains: x}]}]
    """))
    assert run(tmp_path) == 0
    assert run(tmp_path, "--strict") == 1
    s = json.loads((tmp_path / "reports" / "latest.json").read_text())["suites"][0]
    assert s["status"] == "skipped"


def test_validate_and_list_commands(tmp_path, capsys):
    (tmp_path / "s.yaml").write_text("name: x\ntarget: {type: openai}\ncases: [{id: a, input: {}, checks: [{bogus: 1}]}]\n")
    assert main(["validate", str(tmp_path / "s.yaml")]) == 1
    assert main(["list", "suites/*.yaml"]) == 0
    assert main(["power", "--rate", "0.9", "--drop", "0.1"]) == 0


def test_setup_failure_shows_the_steps_own_message(tmp_path, capsys):
    (tmp_path / "s.yaml").write_text(textwrap.dedent("""
        name: needs-deps
        target: {type: command, cwd: ., command: ["true"]}
        setup:
          - run: 'echo "install the agent packages first: pip install -r requirements.txt"; exit 1'
        cases: [{id: a, input: {}, checks: [{exit_code: 0}]}]
    """))
    assert run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "setup failed" in out and "install the agent packages first" in out
    s = json.loads((tmp_path / "reports" / "latest.json").read_text())["suites"][0]
    assert s["status"] == "error" and s["cases"] == []          # one clear error, not N failed cases


def test_small_judge_model_is_flagged():
    from aieval.runner import is_small_model
    assert is_small_model("ollama:llama3.2:3b") and is_small_model("ollama:qwen2.5:1.5b")
    assert is_small_model("ollama:smollm2:360m")
    assert not is_small_model("ollama:qwen2.5:7b") and not is_small_model("ollama:llama3.1:8b")
    assert not is_small_model("anthropic:claude-sonnet-4-5") and not is_small_model("openai:gpt-4.1-mini")


def test_wait_for_step_polls_until_the_url_answers(http_server, tmp_path):
    from aieval.runner import run_steps
    url = http_server(lambda *a: Reply(body={"ok": True}))
    assert run_steps([{"wait_for": {"url": url + "/healthz", "timeout": 5}}], tmp_path, lambda _m: None) is None
    err = run_steps([{"wait_for": {"url": "http://127.0.0.1:9/healthz", "timeout": 0.5}}], tmp_path, lambda _m: None)
    assert "did not answer within" in err
