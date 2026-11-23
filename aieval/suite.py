"""Load and validate YAML suites.

Features:
  * `${VAR}` / `${VAR:-default}` expanded from the environment
  * `defaults:` applied to every case (trials, gate, tags, input, checks)
  * `matrix:` blocks expand into one case per combination of variables, with `when:` rules adding
    checks for matching combinations (used for the MCP auth/scope grid)
  * `perturb:` adds robustness variants (typo, upper, noise...) of a case's text input
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .perturb import PERTURBATIONS, perturb_input

ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-((?:[^{}]|\{[^{}]*\})*))?\}")


def expand(value: Any) -> Any:
    if isinstance(value, str):
        return ENV.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), value)
    if isinstance(value, list):
        return [expand(v) for v in value]
    if isinstance(value, dict):
        return {k: expand(v) for k, v in value.items()}
    return value


def fill(value: Any, variables: dict) -> Any:
    """Replace `{name}` / `{name.field}` with matrix variables. A string that is exactly `{name}` keeps the value's type."""
    def lookup(name: str):
        head, *rest = name.split(".")
        if head not in variables:
            raise KeyError(name)
        cur = variables[head]
        for part in rest:
            cur = cur[part]
        return cur

    if isinstance(value, str):
        whole = re.fullmatch(r"\{([\w.]+)\}", value)
        if whole:
            try:
                return lookup(whole.group(1))
            except (KeyError, TypeError):
                return value

        def sub(m):
            try:
                return str(lookup(m.group(1)))
            except (KeyError, TypeError):
                return m.group(0)
        return re.sub(r"\{([\w.]+)\}", sub, value)
    if isinstance(value, list):
        return [fill(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: fill(v, variables) for k, v in value.items()}
    return value


@dataclass
class Case:
    id: str
    input: dict
    checks: list[dict] = field(default_factory=list)
    judge: dict | None = None
    tags: list[str] = field(default_factory=list)
    labels: dict = field(default_factory=dict)   # answerable: bool, cluster: str, perturbation_of: id
    reference: str | None = None                 # a known-good answer the judge compares against
    trials: int = 1
    gate: str = "soft"                           # hard: any failure fails the run
    skip: str | None = None
    before: list[dict] = field(default_factory=list)   # steps run before each trial (write a file, sleep...)
    eventually: dict | None = None               # {timeout_s, interval_s}: re-try until the checks pass


@dataclass
class Suite:
    name: str
    path: Path
    target: dict
    cases: list[Case]
    description: str = ""
    setup: list[dict] = field(default_factory=list)
    teardown: list[dict] = field(default_factory=list)
    judge: dict = field(default_factory=dict)
    thresholds: dict = field(default_factory=dict)
    dataset_hash: str = ""

    @property
    def base_dir(self) -> Path:
        return self.path.parent


class SuiteError(ValueError):
    pass


def _matches(rule: dict, variables: dict) -> bool:
    for key, want in rule.items():
        options = want if isinstance(want, list) else [want]
        if variables.get(key) not in options:
            return False
    return True


def _expand_matrix(block: dict) -> list[dict]:
    names = list(block["vars"])
    out = []
    for combo in itertools.product(*(block["vars"][n] for n in names)):
        variables = dict(zip(names, combo))
        case = {k: copy.deepcopy(v) for k, v in block.items() if k not in ("vars", "when")}
        case = fill(case, variables)
        case.setdefault("checks", [])
        for rule in block.get("when", []):
            if _matches(rule.get("if", {}), variables):
                case["checks"] += fill(copy.deepcopy(rule.get("checks", [])), variables)
                if "input" in rule:
                    case["input"] = {**(case.get("input") or {}), **fill(copy.deepcopy(rule["input"]), variables)}
                if "gate" in rule:
                    case["gate"] = rule["gate"]
        case.setdefault("labels", {}).update({f"var_{k}": v for k, v in variables.items() if not isinstance(v, (dict, list))})
        out.append(case)
    return out


def _hash_dataset(path: Path, raw_text: str, raw: dict) -> str:
    h = hashlib.sha256(raw_text.encode())
    for extra in raw.get("dataset_files", []):   # corpus files whose change should invalidate baselines
        for p in sorted((path.parent / extra).parent.glob(Path(extra).name)):
            if p.is_file():
                h.update(p.name.encode())
                h.update(p.read_bytes())
    return h.hexdigest()[:16]


def load_suite(path: str | Path) -> Suite:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    raw = expand(yaml.safe_load(text) or {})
    for key in ("name", "target"):
        if key not in raw:
            raise SuiteError(f"{path}: missing '{key}'")
    if "type" not in raw["target"]:
        raise SuiteError(f"{path}: target needs a 'type'")

    defaults = raw.get("defaults") or {}
    entries = list(raw.get("cases") or [])
    for block in raw.get("matrix") or []:
        entries += _expand_matrix(block)
    entries += list(raw.get("final_cases") or [])   # run last, e.g. a rate-limit burst that exhausts quota
    if not entries:
        raise SuiteError(f"{path}: no cases")

    cases, seen = [], set()
    for i, c in enumerate(entries):
        cid = str(c.get("id") or f"case-{i + 1}")
        if cid in seen:
            raise SuiteError(f"{path}: duplicate case id '{cid}'")
        seen.add(cid)
        checks = list(defaults.get("checks", [])) + list(c.get("checks") or [])
        judge = c.get("judge", defaults.get("judge"))
        if not checks and not judge:
            raise SuiteError(f"{path}: case '{cid}' has no checks and no judge, so it cannot fail")
        gate = c.get("gate", defaults.get("gate", "soft"))
        if gate not in ("hard", "soft"):
            raise SuiteError(f"{path}: case '{cid}' gate must be hard or soft")
        cases.append(Case(
            id=cid, input={**(defaults.get("input") or {}), **(c.get("input") or {})}, checks=checks,
            judge=judge, tags=list(defaults.get("tags", [])) + list(c.get("tags") or []),
            labels=dict(c.get("labels") or {}), reference=c.get("reference"),
            trials=int(c.get("trials", defaults.get("trials", 1))), gate=gate, skip=c.get("skip"),
            before=c.get("before") or [], eventually=c.get("eventually")))

    for kind in raw.get("perturb") or []:
        if kind not in PERTURBATIONS:
            raise SuiteError(f"{path}: unknown perturbation '{kind}'. Known: {', '.join(PERTURBATIONS)}")
        for base in [c for c in cases if "perturb" in c.tags and not c.labels.get("perturbation_of")]:
            new_input = perturb_input(base.input, kind, seed=base.id)
            if new_input is None:
                continue
            cases.append(Case(id=f"{base.id}~{kind}", input=new_input, checks=base.checks, judge=base.judge,
                              tags=[t for t in base.tags if t != "perturb"] + ["perturbed"],
                              labels={**base.labels, "perturbation_of": base.id, "perturbation": kind},
                              reference=base.reference, trials=base.trials, gate="soft"))

    return Suite(name=raw["name"], path=path, target=raw["target"], cases=cases,
                 description=raw.get("description", ""), setup=raw.get("setup") or [],
                 teardown=raw.get("teardown") or [], judge=raw.get("judge") or {},
                 thresholds=raw.get("thresholds") or {}, dataset_hash=_hash_dataset(path, text, raw))
