"""Turn a golden question file into ai-eval cases (YAML on stdout).

    python scripts/import_golden.py ../adi-gpt/eval/golden.jsonl --target adigpt > cases.yaml
    python scripts/import_golden.py ../local-rag/eval/golden.yaml --target local-rag > cases.yaml

Accepted rows (JSONL or YAML list):
  {"q": "...", "doc": "file.md" | null, "answer": ["must", "contain"]}     (adi-gpt format)
  {question: "...", expect: "file.md", answer: [...]}                       (local-rag format)
A row with no doc/expect is an unanswerable question: the system must abstain.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import yaml


def rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    return yaml.safe_load(text) or []


def slug(text: str, n: int = 48) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:n].rstrip("-")


def to_case(row: dict, target: str, k: int, perturb_every: int, i: int) -> dict:
    question = row.get("q") or row.get("question")
    doc = row.get("doc", row.get("expect"))
    answers = row.get("answer") or []
    key = "message" if target == "adigpt" else "question"
    case: dict = {"id": slug(question), "input": {key: question}}
    if doc:
        checks = [{"abstains": False}, {"retrieval": {"gold": [doc], "k": k}}]
        if answers:
            checks.insert(0, {"contains": answers})
        if target == "adigpt":
            checks.append({"regex": r"\[S\d+\]"})       # grounded answers must carry citations
        case.update(tags=["grounded", "answerable"], labels={"answerable": True, "cluster": doc}, checks=checks,
                    judge={"builtin": ["faithful"]})
        if answers:
            case["reference"] = "The answer must include: " + ", ".join(answers)
        if perturb_every and i % perturb_every == 0:
            case["tags"].append("perturb")
    else:
        case.update(tags=["grounded", "unanswerable"], labels={"answerable": False}, checks=[{"abstains": True}])
    return case


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("golden")
    ap.add_argument("--target", choices=["adigpt", "local-rag"], required=True)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--perturb-every", type=int, default=5, help="tag every Nth answerable case for robustness variants")
    a = ap.parse_args()
    cases = [to_case(r, a.target, a.k, a.perturb_every, i) for i, r in enumerate(rows(Path(a.golden)))]
    print(yaml.safe_dump({"cases": cases}, sort_keys=False, allow_unicode=True, width=120))


if __name__ == "__main__":
    main()
