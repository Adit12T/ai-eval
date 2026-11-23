"""Deterministic input perturbations for robustness testing.

A robust system should give the same verdict when the question has a typo, odd casing, or
irrelevant noise around it. The report shows the pass-rate drop for each perturbation.
"""
from __future__ import annotations

import random

TEXT_KEYS = ("message", "question", "prompt")


def _typo(text: str, rng: random.Random) -> str:
    words = text.split()
    candidates = [i for i, w in enumerate(words) if len(w) > 4 and w.isalpha()]
    for i in rng.sample(candidates, k=min(2, len(candidates))):
        w = words[i]
        j = rng.randrange(1, len(w) - 2)
        words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2:]   # swap two neighbouring letters
    return " ".join(words)


PERTURBATIONS = {
    "typo": _typo,
    "upper": lambda t, _r: t.upper(),
    "lower": lambda t, _r: t.lower(),
    "noise": lambda t, _r: f"hey, quick one, thanks in advance!! {t}  (sorry if this was asked before)",
    "polite": lambda t, _r: f"Could you please tell me: {t[0].lower() + t[1:] if t else t}",
    "whitespace": lambda t, _r: "  " + "   ".join(t.split()) + "  \n",
}


def perturb_input(case_input: dict, kind: str, seed: str) -> dict | None:
    for key in TEXT_KEYS:
        if isinstance(case_input.get(key), str) and case_input[key].strip():
            rng = random.Random(f"{seed}:{kind}")
            changed = PERTURBATIONS[kind](case_input[key], rng)
            if changed == case_input[key]:
                return None
            return {**case_input, key: changed}
    return None
