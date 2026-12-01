"""性质测试（全枚举 + 蒙特卡洛），只断言数学上成立或经模拟确认的结论。

- HT 总量估计在 SRSWOR 簇单元设计下无偏；
- 单叶经典 SRSWOR（所有 π_ij>0、单元等大小）下 SYG 严格设计无偏；
- 跨叶不等大小簇单元设计下，记录 SYG 的相对偏差方向，固化“低估”事实，
  防止后续把该口径误宣传为严格无偏。
"""
import _bootstrap  # noqa: F401  -I 模式路径引导
import random
import unittest
from itertools import combinations

from seam_audit.sampling import (
    binomial_working_variance,
    pair_joint_inclusion,
    root_variance,
    sen_yates_grundy_variance,
    union_leaf_inclusion_probability,
)


CLUSTER_SEAMS = [
    ("S1", frozenset({0, 1})),
    ("S2", frozenset({2})),
    ("S3", frozenset({3, 4})),
    ("S4", frozenset({5})),
    ("S5", frozenset({6})),
    ("S6", frozenset({7})),
    ("S7", frozenset({8, 9})),
    ("S8", frozenset({10, 11})),
]
CLUSTER_TRUTH = {"S1": 1, "S2": 0, "S3": 1, "S4": 0, "S5": 1, "S6": 0, "S7": 1, "S8": 0}


def enumerate_design(seams_def, truth, n, population):
    pi = {sid: union_leaf_inclusion_probability(len(leaves), n, population)
          for sid, leaves in seams_def}
    totals, syg_values, working_values, skipped = [], [], [], 0
    for subset in combinations(range(population), n):
        drawn = frozenset(subset)
        rows = []
        total = 0.0
        for sid, leaves in seams_def:
            hit = bool(leaves & drawn)
            indicator = truth[sid] if hit else 0
            total += indicator / pi[sid]
            rows.append({
                "observed": hit, "indicator": indicator, "leaf_set": leaves,
                "inclusion_probability": pi[sid],
                "weighted_indicator": indicator / pi[sid],
            })
        totals.append(total)
        syg, skip = sen_yates_grundy_variance(rows, n=n, population=population)
        skipped += skip
        syg_values.append(syg)
        working = binomial_working_variance(
            [r["indicator"] for r in rows if r["observed"]],
            [r["inclusion_probability"] for r in rows if r["observed"]],
        )
        working_values.append(working)
    mean = sum(totals) / len(totals)
    exact_var = sum((x - mean) ** 2 for x in totals) / len(totals)
    return {
        "mean": mean,
        "exact_var": exact_var,
        "mean_syg": sum(syg_values) / len(syg_values),
        "skipped_pairs": skipped,
        "mean_working": sum(working_values) / len(working_values),
    }


class DesignPropertyTests(unittest.TestCase):
    def test_ht_unbiased_full_enumeration(self):
        for n in (2, 3, 4, 6):
            result = enumerate_design(CLUSTER_SEAMS, CLUSTER_TRUTH, n, 12)
            self.assertAlmostEqual(result["mean"], sum(CLUSTER_TRUTH.values()), places=9)

    def test_ht_unbiased_monte_carlo(self):
        n, population, reps = 4, 12, 6000
        pi = {sid: union_leaf_inclusion_probability(len(leaves), n, population)
              for sid, leaves in CLUSTER_SEAMS}
        rng = random.Random(424242)
        totals = []
        for _ in range(reps):
            drawn = frozenset(rng.sample(range(population), n))
            totals.append(sum(
                CLUSTER_TRUTH[sid] / pi[sid]
                for sid, leaves in CLUSTER_SEAMS if leaves & drawn
            ))
        empirical_mean = sum(totals) / reps
        empirical_var = sum((x - empirical_mean) ** 2 for x in totals) / (reps - 1)
        se_mean = (empirical_var / reps) ** 0.5
        self.assertLess(abs(empirical_mean - sum(CLUSTER_TRUTH.values())), 3 * se_mean)

    def test_syg_strictly_unbiased_for_single_leaf_design(self):
        seams_def = [(f"U{i}", frozenset({i})) for i in range(5)]
        truth = {"U0": 1, "U1": 1, "U2": 0, "U3": 0, "U4": 0}
        result = enumerate_design(seams_def, truth, 2, 5)
        self.assertEqual(result["skipped_pairs"], 0)
        self.assertAlmostEqual(result["mean_syg"], result["exact_var"], places=9)

    def test_cluster_syg_underestimates_design_variance(self):
        # 固化经验事实：跨叶不等大小单元下 SYG 期望低于真实设计方差。
        result = enumerate_design(CLUSTER_SEAMS, CLUSTER_TRUTH, 4, 12)
        self.assertLess(result["mean_syg"], result["exact_var"])

    def test_nominal_coverage_below_95_in_cluster_design(self):
        n, population, reps = 4, 12, 4000
        pi = {sid: union_leaf_inclusion_probability(len(leaves), n, population)
              for sid, leaves in CLUSTER_SEAMS}
        rng = random.Random(7)
        true_total = sum(CLUSTER_TRUTH.values())
        covered = 0
        for _ in range(reps):
            drawn = frozenset(rng.sample(range(population), n))
            rows, hat = [], 0.0
            for sid, leaves in CLUSTER_SEAMS:
                hit = bool(leaves & drawn)
                indicator = CLUSTER_TRUTH[sid] if hit else 0
                hat += indicator / pi[sid]
                if hit:
                    rows.append({
                        "observed": True, "indicator": indicator, "leaf_set": leaves,
                        "inclusion_probability": pi[sid],
                        "weighted_indicator": indicator / pi[sid],
                    })
            variance, _ = sen_yates_grundy_variance(rows, n=n, population=population)
            if abs(hat - true_total) <= 1.96 * root_variance(variance):
                covered += 1
        coverage = covered / reps
        self.assertLess(coverage, 0.90)  # 标称 95%，簇设计下实际覆盖明显偏低

    def test_joint_probability_enumeration(self):
        n, population = 3, 8
        for a_set, b_set, overlap in [
            (frozenset({0, 1}), frozenset({2}), 0),
            (frozenset({0, 1}), frozenset({1, 2}), 1),
        ]:
            hits = total = 0
            for subset in combinations(range(population), n):
                drawn = set(subset)
                total += 1
                if drawn & a_set and drawn & b_set:
                    hits += 1
            self.assertAlmostEqual(
                hits / total,
                pair_joint_inclusion(len(a_set), len(b_set), overlap, n, population),
            )

    def test_certain_inclusion_weight_one(self):
        self.assertEqual(union_leaf_inclusion_probability(9, 2, 10), 1.0)


if __name__ == "__main__":
    unittest.main()
