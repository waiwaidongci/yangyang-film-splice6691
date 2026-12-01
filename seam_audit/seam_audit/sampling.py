"""SRSWOR 抽样概率与 Horvitz-Thompson / Sen-Yates-Grundy 估计公式。"""
from __future__ import annotations

from math import comb, sqrt

from .util import AuditError


def leaf_inclusion_probability(n: int, population: int) -> float:
    """单个叶子的入样概率 π = n/N。"""
    if not 1 <= n <= population:
        raise AuditError("抽样数 n 必须满足 1 <= n <= N。")
    return n / population


def leaf_pair_inclusion_probability(n: int, population: int) -> float:
    """两个不同叶子同时入样的概率 π_ij = n(n-1)/(N(N-1))。

    n=1 时为 0：单样本设计没有联合入样的叶子对，SYG 方差不可用。
    """
    if not 1 <= n <= population:
        raise AuditError("抽样数 n 必须满足 1 <= n <= N。")
    if population < 2:
        return 0.0
    return n * (n - 1) / (population * (population - 1))


def union_leaf_inclusion_probability(k: int, n: int, population: int) -> float:
    """一条接缝覆盖 k 个框架叶子，至少一个入样的概率。

    P(至少一个入样) = 1 - C(N-k, n)/C(N, n)。
    当 n+k>N 时不可能全部漏抽，概率为 1；权重因此为 1。
    """
    if k <= 0:
        raise AuditError("接缝覆盖叶子数必须为正。")
    if k > population:
        raise AuditError("接缝覆盖叶子数 k 不能超过总体 N。")
    if n + k > population:
        return 1.0
    return 1.0 - comb(population - k, n) / comb(population, n)


def pair_joint_inclusion(k_i: int, k_j: int, overlap: int, n: int, population: int) -> float:
    """两条接缝至少各有一个叶子入样的联合概率。

    A、B 为两条接缝的叶子集合，|A|=k_i、|B|=k_j、交集大小 overlap，
    利用 P(A∪B 全漏)=C(N-|A∪B|,n)/C(N,n) 与单缝全漏概率：
        π_ij = 1 - P(A漏) - P(B漏) + P(A∪B漏)。
    """
    if overlap > min(k_i, k_j):
        raise AuditError("交集叶子数不能超过任一接缝的叶子数。")
    union_size = k_i + k_j - overlap
    if union_size > population:
        raise AuditError("两条接缝覆盖的叶子并集超过总体 N。")

    def all_missed(k: int) -> float:
        if n + k > population:
            return 0.0
        return comb(population - k, n) / comb(population, n)

    union_missed = 0.0 if n + union_size > population else (
        comb(population - union_size, n) / comb(population, n)
    )
    return 1.0 - all_missed(k_i) - all_missed(k_j) + union_missed


def horvitz_thompson_total(indicators, inclusion_probabilities) -> float:
    """HT 总量估计：Σ y_k/π_k，未入样项 y=0 不贡献。"""
    return sum(y / pi for y, pi in zip(indicators, inclusion_probabilities) if y)


def sen_yates_grundy_variance(seams, *, n: int, population: int):
    """返回 (SYG 方差, 因联合概率为 0 而跳过的接缝对数量)。

    对全部入样接缝的无序对求和（indicator=0 的缝也必须参与，
    它们与漏判缝之间的交叉项不可省略）：
        V̂_SYG = Σ_{i<j} (π_iπ_j-π_ij)/π_ij · (y_i/π_i - y_j/π_j)^2

    适用前提：所有入样接缝对的联合概率 π_ij>0。当接缝跨多个叶子、
    且 n 较小时，部分接缝对在设计上不可能同时入样（π_ij=0），
    此时 SYG 不是设计无偏估计，调用方必须同时报告跳过对数与保守上界。
    """
    observed = [s for s in seams if s["observed"]]
    skipped_zero_pi = 0
    total = 0.0
    for i in range(len(observed)):
        left = observed[i]
        for j in range(i + 1, len(observed)):
            right = observed[j]
            overlap = len(left["leaf_set"] & right["leaf_set"])
            pi_ij = pair_joint_inclusion(
                len(left["leaf_set"]), len(right["leaf_set"]), overlap, n, population,
            )
            if pi_ij <= 0:
                skipped_zero_pi += 1
                continue
            weighted_delta = left["weighted_indicator"] - right["weighted_indicator"]
            total += (left["inclusion_probability"] * right["inclusion_probability"] - pi_ij) \
                / pi_ij * weighted_delta * weighted_delta
    return max(total, 0.0), skipped_zero_pi


def binomial_working_variance(observed_indicators, inclusion_probabilities):
    """样本工作方差：把入样加权指示量按独立伯努利近似，Σ (1-π_k)(y_k/π_k)^2。

    仅用于报告相对标准误；忽略接缝间负相关，不声称设计无偏或覆盖。
    未入样项 y=0 不贡献。
    """
    total = 0.0
    for y, pi in zip(observed_indicators, inclusion_probabilities):
        if y:
            total += (1.0 - pi) * (1.0 / pi) ** 2
    return max(total, 0.0)


def normal_confidence_interval(estimate: float, standard_error: float, *, z: float = 1.96,
                               lower_bound: float = 0.0, upper_bound: float | None = None):
    lower = estimate - z * standard_error
    upper = estimate + z * standard_error
    lower = max(lower_bound, lower)
    if upper_bound is not None:
        upper = min(upper_bound, upper)
    return lower, upper


def relative_standard_error(estimate: float, standard_error: float) -> float | None:
    if estimate <= 0:
        return None
    return standard_error / estimate


def root_variance(variance: float) -> float:
    return sqrt(max(variance, 0.0))
