import math

from aieval.stats import (cases_needed, cohen_kappa, mcnemar_exact, paired_bootstrap, pass_at_k, pass_hat_k,
                          percentile, wilson)


def test_wilson_interval_known_value():
    lo, hi = wilson(8, 10)
    assert math.isclose(lo, 0.490, abs_tol=0.002) and math.isclose(hi, 0.943, abs_tol=0.002)
    assert wilson(0, 0) == (0.0, 0.0)
    lo, hi = wilson(10, 10)
    assert hi == 1.0 and lo > 0.69


def test_pass_at_k_and_pass_hat_k():
    assert pass_at_k(5, 0, 3) == 0.0
    assert pass_at_k(5, 5, 3) == 1.0
    assert math.isclose(pass_hat_k(5, 4, 1), 0.8)
    assert math.isclose(pass_hat_k(5, 4, 5), 0.0)
    assert math.isclose(pass_hat_k(10, 9, 8), math.comb(9, 8) / math.comb(10, 8))
    # reliability decays with k even when single-trial success is high
    assert pass_hat_k(10, 9, 5) < pass_hat_k(10, 9, 1)


def test_mcnemar_exact():
    assert mcnemar_exact(0, 0) == 1.0
    assert math.isclose(mcnemar_exact(0, 6), 2 / 2 ** 6)       # 0.03125
    assert mcnemar_exact(3, 3) == 1.0
    assert mcnemar_exact(10, 1) < 0.05


def test_paired_bootstrap_detects_drop_and_clusters_widen_interval():
    before = {f"c{i}": 1.0 for i in range(40)}
    after = {f"c{i}": (0.0 if i < 12 else 1.0) for i in range(40)}
    delta, lo, hi = paired_bootstrap(before, after)
    assert math.isclose(delta, -0.3) and hi < 0
    clusters = {f"c{i}": f"g{i // 10}" for i in range(40)}       # failures concentrated in one group
    _, clo, chi = paired_bootstrap(before, after, clusters)
    assert (chi - clo) > (hi - lo)


def test_cohen_kappa():
    assert cohen_kappa(["PASS", "FAIL"] * 5, ["PASS", "FAIL"] * 5) == 1.0
    assert cohen_kappa(["PASS", "PASS", "FAIL", "FAIL"], ["PASS", "FAIL", "PASS", "FAIL"]) == 0.0


def test_percentile_and_power():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    assert percentile([], 0.9) == 0.0
    assert cases_needed(0.85, 0.10) > cases_needed(0.85, 0.20) > 0
