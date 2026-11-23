import textwrap

import pytest

from aieval.suite import SuiteError, load_suite


def write(tmp_path, text, name="s.yaml"):
    p = tmp_path / name
    p.write_text(textwrap.dedent(text))
    return p


def test_env_expansion_defaults_and_nested_braces(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_URL", "http://x:1")
    s = load_suite(write(tmp_path, """
        name: t
        target: {type: openai, url: "${MY_URL}", other: "${UNSET_VAR:-{suite_dir}/a}"}
        cases: [{id: a, input: {prompt: hi}, checks: [{contains: hi}]}]
    """))
    assert s.target["url"] == "http://x:1"
    assert s.target["other"] == "{suite_dir}/a"


def test_defaults_merge_and_gate_validation(tmp_path):
    s = load_suite(write(tmp_path, """
        name: t
        target: {type: openai}
        defaults: {trials: 3, input: {mode: general}, checks: [{exit_code: 0}], tags: [base]}
        cases:
          - {id: a, input: {prompt: hi}, checks: [{contains: hi}], gate: hard, tags: [x]}
    """))
    c = s.cases[0]
    assert c.trials == 3 and c.input == {"mode": "general", "prompt": "hi"}
    assert c.checks == [{"exit_code": 0}, {"contains": "hi"}] and c.tags == ["base", "x"] and c.gate == "hard"
    with pytest.raises(SuiteError):
        load_suite(write(tmp_path, """
            name: t
            target: {type: openai}
            cases: [{id: a, input: {}, checks: [{contains: x}], gate: maybe}]
        """, "bad.yaml"))


def test_case_without_checks_or_judge_is_rejected(tmp_path):
    with pytest.raises(SuiteError, match="cannot fail"):
        load_suite(write(tmp_path, """
            name: t
            target: {type: openai}
            cases: [{id: a, input: {prompt: x}}]
        """))


def test_duplicate_ids_rejected(tmp_path):
    with pytest.raises(SuiteError, match="duplicate"):
        load_suite(write(tmp_path, """
            name: t
            target: {type: openai}
            cases: [{id: a, input: {}, checks: [{contains: x}]}, {id: a, input: {}, checks: [{contains: x}]}]
        """))


def test_matrix_expansion_with_rules_inputs_and_dotted_vars(tmp_path):
    s = load_suite(write(tmp_path, """
        name: t
        target: {type: mcp, url: http://x}
        cases: [{id: first, input: {}, checks: [{status: 200}]}]
        matrix:
          - id: "authz-{auth}-{tool.name}"
            vars:
              auth: [none, eng]
              tool: [{name: a, n: 1}, {name: b, n: 2}]
            input: {auth: "{auth}", tool: "{tool.name}", count: "{tool.n}"}
            when:
              - if: {auth: none}
                checks: [{status: 401}]
              - if: {auth: eng, tool: [{name: a, n: 1}]}
                checks: [{mcp_denied: false}]
                input: {arguments: {x: 1}}
              - if: {auth: eng, tool: [{name: b, n: 2}]}
                checks: [{mcp_denied: true}]
        final_cases: [{id: last, input: {}, checks: [{status: 200}]}]
    """))
    ids = [c.id for c in s.cases]
    assert ids == ["first", "authz-none-a", "authz-none-b", "authz-eng-a", "authz-eng-b", "last"]
    by = {c.id: c for c in s.cases}
    assert by["authz-none-b"].checks == [{"status": 401}]
    assert by["authz-eng-a"].input == {"auth": "eng", "tool": "a", "count": 1, "arguments": {"x": 1}}
    assert by["authz-eng-b"].checks == [{"mcp_denied": True}]


def test_matrix_case_with_no_matching_rule_is_rejected(tmp_path):
    with pytest.raises(SuiteError, match="cannot fail"):
        load_suite(write(tmp_path, """
            name: t
            target: {type: mcp, url: http://x}
            matrix:
              - id: "m-{v}"
                vars: {v: [1, 2]}
                input: {}
                when: [{if: {v: 1}, checks: [{status: 200}]}]
        """))


def test_perturbations_create_labelled_variants(tmp_path):
    s = load_suite(write(tmp_path, """
        name: t
        target: {type: openai}
        perturb: [typo, upper]
        cases:
          - {id: q, input: {prompt: "Which port does the billing service listen on?"}, checks: [{contains: x}], tags: [perturb]}
          - {id: r, input: {prompt: "untouched"}, checks: [{contains: x}]}
    """))
    ids = [c.id for c in s.cases]
    assert ids == ["q", "r", "q~typo", "q~upper"]
    up = s.cases[3]
    assert up.input["prompt"].isupper() and up.labels["perturbation_of"] == "q" and "perturbed" in up.tags
    assert s.cases[2].input["prompt"] != s.cases[0].input["prompt"]


def test_dataset_hash_changes_with_corpus(tmp_path):
    (tmp_path / "corpus").mkdir()
    (tmp_path / "corpus" / "a.md").write_text("one")
    text = """
        name: t
        target: {type: openai}
        dataset_files: ["corpus/*"]
        cases: [{id: a, input: {}, checks: [{contains: x}]}]
    """
    h1 = load_suite(write(tmp_path, text)).dataset_hash
    (tmp_path / "corpus" / "a.md").write_text("two")
    assert load_suite(write(tmp_path, text)).dataset_hash != h1


def test_shipped_suites_all_load():
    from pathlib import Path
    paths = sorted(Path(__file__).resolve().parent.parent.joinpath("suites").glob("*.yaml"))
    assert len(paths) >= 6
    for p in paths:
        s = load_suite(p)
        assert s.cases, p
