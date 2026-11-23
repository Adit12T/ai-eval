"""Statistics for trustworthy comparisons. Pure Python, no numpy needed.

* Wilson score interval for pass rates (behaves well for small n and rates near 0 or 1)
* pass@k (at least one of k trials passes) and pass^k (all k trials pass), using the unbiased
  estimators from the Codex and tau-bench papers
* exact McNemar test for paired pass/fail comparison of two runs on the same cases
* paired bootstrap confidence interval for the change in pass rate, clustered when cases share a group
* Cohen's kappa for judge-versus-human agreement
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from math import comb


def wilson(passed: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = passed / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def pass_at_k(n: int, c: int, k: int) -> float:
    """Probability that at least one of k sampled trials passes, given c passes out of n."""
    if k > n:
        return float(c > 0)
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Probability that all k sampled trials pass (tau-bench reliability metric)."""
    if k > n:
        return float(c == n)
    return comb(c, k) / comb(n, k)


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value. b = passed before & failed now, c = failed before & passed now."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def paired_bootstrap(before: dict[str, float], after: dict[str, float], clusters: dict[str, str] | None = None,
                     iters: int = 2000, seed: int = 7) -> tuple[float, float, float]:
    """Delta (after - before) in mean score over shared cases, with a 95% bootstrap CI.

    When `clusters` maps case -> group, whole groups are resampled (cases on the same document
    are correlated, and treating them as independent makes the interval too narrow).
    """
    shared = sorted(set(before) & set(after))
    if not shared:
        return 0.0, 0.0, 0.0
    groups: dict[str, list[str]] = defaultdict(list)
    for case in shared:
        groups[(clusters or {}).get(case, case)].append(case)
    keys = list(groups)
    diffs = {g: [after[c] - before[c] for c in groups[g]] for g in keys}
    delta = sum(sum(d) for d in diffs.values()) / len(shared)
    rng = random.Random(seed)
    samples = []
    for _ in range(iters):
        pick = [rng.choice(keys) for _ in keys]
        total = sum(sum(diffs[g]) for g in pick)
        count = sum(len(diffs[g]) for g in pick)
        samples.append(total / count)
    samples.sort()
    return delta, samples[int(0.025 * iters)], samples[int(0.975 * iters) - 1]


def cohen_kappa(a: list[str], b: list[str]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    labels = sorted(set(a) | set(b))
    n = len(a)
    observed = sum(x == y for x, y in zip(a, b)) / n
    expected = sum((a.count(lab) / n) * (b.count(lab) / n) for lab in labels)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = (len(s) - 1) * q
    lo, hi = math.floor(idx), math.ceil(idx)
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def cases_needed(baseline_rate: float, drop: float, power: float = 0.8, alpha: float = 0.05) -> int:
    """Rough number of cases needed to detect a drop in pass rate (two-proportion normal approximation)."""
    z_a = {0.05: 1.96, 0.1: 1.645, 0.01: 2.576}.get(alpha, 1.96)
    z_b = {0.8: 0.8416, 0.9: 1.2816, 0.95: 1.645}.get(power, 0.8416)
    p1, p2 = baseline_rate, max(0.0, baseline_rate - drop)
    pbar = (p1 + p2) / 2
    num = (z_a * math.sqrt(2 * pbar * (1 - pbar)) + z_b * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2
    return math.ceil(num / (drop ** 2)) if drop > 0 else 0
