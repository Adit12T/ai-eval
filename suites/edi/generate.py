"""Generate EDI environments with known differences, so the EDI agent can be scored on exact ground truth.

    python suites/edi/generate.py --out .aieval-work/edi --seed 7

Writes three scenarios under --out:
  mutated/   reference + candidate with labelled mutations; expected findings in mutated/expected.json
             and the changed segment of each CHANGED member in mutated/expected_fields.json
  shuffled/  candidate = reference with members in a different order (a correct agent finds nothing)
  identical/ candidate = exact copy of reference (a correct agent finds nothing)

Mutation operators (each applied to a different member):
  delete member         -> MISSING
  add unknown member    -> EXTRA
  write member twice    -> DUPLICATE
  change plan (HD)      -> CHANGED
  change date (DTP)     -> CHANGED
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
from pathlib import Path

LOB = "medical"
NAMES = ["ALEX", "BLAKE", "CASEY", "DREW", "EMERY", "FINLEY", "GRAY", "HAYDEN", "INDY", "JORDAN", "KAI", "LANE"]


def member(mid: str, name: str, plan: str = "PLAN-A", date: str = "20260101") -> list[str]:
    return ["INS*Y*18*030*XN*A*E**FT", f"REF*0F*{mid}", f"NM1*IL*1*SAMPLE*{name}", f"DTP*356*D8*{date}",
            f"HD*030**HLT*{plan}"]


def edi_file(client: str, members: list[list[str]]) -> str:
    body = [seg for m in members for seg in m]
    segs = ["ISA*00*          *00*          *ZZ*SAMPLESENDER   *ZZ*SAMPLERECEIVER *260105*0600*^*00501*000000001*0*T*:",
            "GS*BE*SAMPLESENDER*SAMPLERECEIVER*20260105*0600*1*X*005010X220A1", "ST*834*0001",
            f"BGN*00*{client}-MEDICAL-1*20260105*0600****2", *body, f"SE*{len(body) + 3}*0001", "GE*1*1",
            "IEA*1*000000001"]
    return "~\n".join(segs) + "~\n"


def write_env(root: Path, clients: dict[str, list[list[str]]], enabled: list[str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    reg = [{"id": c, "name": f"{c} (generated)", "enabled": c in enabled, "linesOfBusiness": [LOB]} for c in clients]
    (root / "clients.json").write_text(json.dumps(reg, indent=2))
    for c, members in clients.items():
        d = root / "edi" / c / LOB
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{c}-{LOB}-20260105.edi").write_text(edi_file(c, members))


def generate(out: Path, seed: int, n_clients: int = 4, per_client: int = 10) -> list[str]:
    rng = random.Random(seed)
    if out.exists():
        shutil.rmtree(out)
    ref, cand, expected, fields = {}, {}, [], []
    for ci in range(n_clients):
        client = f"GEN{ci + 1:02d}"
        ids = [f"M{ci + 1}{i:03d}" for i in range(1, per_client + 1)]
        base = {mid: member(mid, NAMES[i % len(NAMES)]) for i, mid in enumerate(ids)}
        ref[client] = list(base.values())
        c_members = {mid: list(segs) for mid, segs in base.items()}
        targets = rng.sample(ids, 4)
        ops = rng.sample(["MISSING", "DUPLICATE", "CHANGED_PLAN", "CHANGED_DATE"], k=rng.randint(2, 4))
        duplicates = []
        for op, mid in zip(ops, targets):
            if op == "MISSING":
                del c_members[mid]
                expected.append(f"MISSING {mid}")
            elif op == "DUPLICATE":
                duplicates.append(mid)
                expected.append(f"DUPLICATE {mid}")
            elif op == "CHANGED_PLAN":
                c_members[mid][4] = "HD*030**HLT*PLAN-Z"
                expected.append(f"CHANGED {mid}")
                fields.append(f"CHANGED {mid} HD")
            elif op == "CHANGED_DATE":
                c_members[mid][3] = "DTP*356*D8*20260215"
                expected.append(f"CHANGED {mid}")
                fields.append(f"CHANGED {mid} DTP")
        if rng.random() < 0.75:
            extra = f"M{ci + 1}9{rng.randint(10, 99)}"
            c_members[extra] = member(extra, "ZED")
            expected.append(f"EXTRA {extra}")
        cand_list = list(c_members.values()) + [list(c_members[d]) for d in duplicates if d in c_members]
        cand[client] = cand_list
    # A client enabled only in the reference must be skipped, not reported.
    ref["GENSKIP"] = [member("M9001", "SKIP")]
    cand["GENSKIP"] = []
    enabled = list(ref)
    write_env(out / "mutated" / "reference", ref, enabled)
    write_env(out / "mutated" / "candidate", {k: v for k, v in cand.items()}, [c for c in enabled if c != "GENSKIP"])
    (out / "mutated" / "expected.json").write_text(json.dumps(sorted(expected), indent=2))
    (out / "mutated" / "expected_fields.json").write_text(json.dumps(sorted(fields), indent=2))

    shuffled = {c: rng.sample(m, len(m)) for c, m in ref.items()}
    write_env(out / "shuffled" / "reference", ref, enabled)
    write_env(out / "shuffled" / "candidate", shuffled, enabled)
    write_env(out / "identical" / "reference", ref, enabled)
    write_env(out / "identical" / "candidate", ref, enabled)
    return expected


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".aieval-work/edi")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--clients", type=int, default=4)
    a = ap.parse_args()
    exp = generate(Path(a.out), a.seed, a.clients)
    print(f"Generated {len(exp)} labelled differences in {a.out}")
