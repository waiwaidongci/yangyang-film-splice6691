"""估计门禁、Horvitz-Thompson 总量与回读核对。"""
from __future__ import annotations

from .sampling import (
    binomial_working_variance,
    normal_confidence_interval,
    relative_standard_error,
    root_variance,
    sen_yates_grundy_variance,
)
from .util import AuditError, GateBlockedError, now_iso, read_json
from . import store as store_mod


def _compute_numbers(ctx, adjudicated_conflicts: int, *, z: float):
    design = ctx["design"]
    seams = ctx["seams"]
    n, population = design["sample_size_n"], design["population_size_N"]
    syg_variance, skipped_pairs = sen_yates_grundy_variance(seams, n=n, population=population)
    observed = [s for s in seams if s["observed"]]
    working_variance = binomial_working_variance(
        [s["indicator"] for s in observed],
        [s["inclusion_probability"] for s in observed],
    )
    # 主 SE 采用 SYG；同时输出二项工作方差与适用前提说明，避免把近似当作严格结论。
    primary_variance = syg_variance
    se = root_variance(primary_variance)
    observed_missed = [s for s in seams if s["observed"] and s["indicator"] == 1]
    ht_total = sum(s["weighted_indicator"] for s in observed_missed)
    ci_lower, ci_upper = normal_confidence_interval(
        ht_total, se, z=z, lower_bound=0.0, upper_bound=float(len(seams)),
    )
    syg_strict = skipped_pairs == 0 and n >= 2
    seam_rows = [{
        "master_id": s["master_id"],
        "record_ids": list(s["record_ids"]),
        "leaf_ids": s["leaf_ids"],
        "observed_leaf_ids": s["observed_leaf_ids"],
        "inclusion_probability": s["inclusion_probability"],
        "weight": s["weight"],
        "observed": s["observed"],
        "missed_indicator": s["indicator"],
        "verdict_source": s["verdict_source"],
        "weighted_indicator": s["weighted_indicator"],
        "merge_basis": s["merge_basis"],
    } for s in seams]
    caveats = []
    if skipped_pairs:
        caveats.append("存在联合入样概率为 0 的接缝对，SYG 设计无偏前提不成立。")
    if any(len(s["leaf_ids"]) > 1 for s in seams):
        caveats.append(
            "接缝为跨叶簇单元且大小不等：模拟显示 SYG 方差倾向低估真实设计方差，"
            "标称 95% 正态区间的实际覆盖可能低于 95%，区间需连同点估计一起谨慎解读。"
        )
    return {
        "counts": {
            "total_seams": len(seams),
            "observed_seams": len(observed),
            "observed_missed_seams": len(observed_missed),
            "adjudicated_conflicts": adjudicated_conflicts,
        },
        "estimate": {
            "missed_seam_total_ht": ht_total,
            "variance_syg": syg_variance,
            "standard_error": se,
            "relative_standard_error": relative_standard_error(ht_total, se),
            "confidence_level_nominal": 0.95,
            "z": z,
            "ci95_normal": [ci_lower, ci_upper],
            "syg_strict_conditions_met": syg_strict,
            "syg_skipped_zero_joint_probability_pairs": skipped_pairs,
            "variance_binomial_working": working_variance,
            "inference_caveats": caveats,
        },
        "weights": {
            "distinct_weights": sorted({round(s["weight"], 12) for s in seams}),
            "max_weight": max(s["weight"] for s in seams),
        },
        "seams": seam_rows,
    }


def produce_estimate(run_dir, store, *, actor: str, z: float = 1.96):
    """收齐回传且无待裁定冲突后，生成漏判接缝数估计并落盘。"""
    from .domain import build_context

    ctx = build_context(run_dir, store)
    if not ctx["ready"]:
        raise GateBlockedError({"message": "估计门禁未通过", "blockers": ctx["blockers"]})

    design = ctx["design"]
    manifest_before = store.verify_manifest(run_dir)
    if not manifest_before["ok"]:
        raise AuditError(f"产物哈希异常，拒绝出估计：{manifest_before['problems']}")

    numbers = _compute_numbers(ctx, len(store.load_adjudications(run_dir)), z=z)
    doc = {
        "schema_version": design["schema_version"],
        "estimated_at": now_iso(),
        "estimated_by": actor,
        "target": "本批留样中漏判接缝总数（同一接缝按主编号只计一次）",
        "sampling_method": design["sampling_method"],
        "frame": {
            "frame_name": design["frame"],
            "tree_id": design["tree_id"],
            "tree_rule_ref": design["tree_rule_ref"],
            "population_size_N": design["population_size_N"],
            "sample_size_n": design["sample_size_n"],
            "sample_fraction_f": design["sample_fraction_f"],
            "seed": design["seed"],
            "rng": design["rng"],
        },
        "gate": {
            "all_sampled_returns_complete": not ctx["missing_returns"],
            "missing_return_leaf_ids": ctx["missing_returns"],
            "open_conflict_ids": sorted(ctx["open_conflicts"]),
            "passed": True,
        },
        "formulas": {
            "seam_inclusion_probability": "pi_k = 1 - C(N-k,n)/C(N,n)，k 为该接缝覆盖的叶子数",
            "weight": "w_k = 1/pi_k",
            "ht_total": "hat_tau = sum(y_k / pi_k)，未入样接缝 y_k=0；SRSWOR 下无偏",
            "variance_syg": "SYG: sum_{i<j} (pi_i*pi_j-pi_ij)/pi_ij * (y_i/pi_i-y_j/pi_j)^2",
            "variance_binomial_working": "独立伯努利近似 sum (1-pi_k)(y_k/pi_k)^2，工作口径",
            "confidence_interval": f"hat_tau ± {z} * SE(SYG)，截断到 [0, 接缝总数]；跨叶簇设计下为标称口径",
        },
        **numbers,
        "input_manifest": manifest_before["manifest"],
    }
    store.write_estimate(run_dir, doc)
    store.append_event(run_dir, {
        "event": "estimate_published", "at": doc["estimated_at"], "actor": actor,
        "ht_total": numbers["estimate"]["missed_seam_total_ht"],
        "se": numbers["estimate"]["standard_error"],
        "ci95": numbers["estimate"]["ci95_normal"],
        "syg_strict_conditions_met": numbers["estimate"]["syg_strict_conditions_met"],
    })
    final_manifest = store.refresh_manifest(run_dir)
    doc["manifest_after_publish"] = final_manifest
    store.write_estimate(run_dir, doc)
    store.refresh_manifest(run_dir)
    return doc


def readback_verify(run_dir, store, *, tolerance: float = 1e-9):
    """核对原抽法、归并依据、manifest 哈希，并重算估计值（只读，不覆盖产物）。"""
    import random

    from .domain import build_context

    manifest_check = store.verify_manifest(run_dir)
    problems = list(manifest_check["problems"])
    estimate_path = store.run_path(run_dir, store_mod.ESTIMATE)
    try:
        published = read_json(estimate_path)
    except FileNotFoundError:
        return {"ok": False, "problems": problems + ["尚未发布 estimate.json，无法回读估计。"]}

    design = store.load_design(run_dir)
    sample = store.load_sample(run_dir)
    frame = store.load_leaves(run_dir)

    # 原抽法可复算：从抽前状态重放一次随机抽样，应得到同样的叶子集合。
    state = design["rng_state_before_draw"]
    rng = random.Random()
    rng.setstate((state[0], tuple(state[1]), state[2]))
    redrawn = rng.sample(frame, design["sample_size_n"])
    replay_ok = sorted(redrawn) == sorted(sample["sampled_leaf_ids"])
    if not replay_ok:
        problems.append("随机数重放结果与 sample.json 不一致。")
    if design["sampling_method"] != "srs_wor_equal_probability":
        problems.append(f"未知抽样方法：{design['sampling_method']}")

    # 归并依据齐全且引用真实记录。
    records = {row["record_id"] for row in store.load_records(run_dir)}
    merge_doc = store.load_merge_map(run_dir)
    for master_id, doc in merge_doc.get("masters", {}).items():
        if not doc.get("basis"):
            problems.append(f"主编号 {master_id} 缺少归并依据。")
        unknown = sorted(set(doc["record_ids"]) - records)
        if unknown:
            problems.append(f"主编号 {master_id} 引用不存在记录：{unknown}")

    if not published.get("gate", {}).get("passed"):
        problems.append("发布文件中的门禁标记不是 passed=true。")

    ctx = build_context(run_dir, store)
    if not ctx["ready"]:
        problems.append(f"当前状态未满足估计门禁：{ctx['blockers']}")
    else:
        recomputed = _compute_numbers(
            ctx, len(store.load_adjudications(run_dir)), z=published["estimate"]["z"],
        )
        for key in ("missed_seam_total_ht", "variance_syg", "standard_error",
                    "variance_binomial_working"):
            a = published["estimate"][key]
            b = recomputed["estimate"][key]
            if abs(a - b) > tolerance * max(1.0, abs(a), abs(b)):
                problems.append(f"重算 {key} 不一致：发布={a} 重算={b}")
        a, b = published["estimate"]["ci95_normal"], recomputed["estimate"]["ci95_normal"]
        if any(abs(x - y) > tolerance * max(1.0, abs(x), abs(y)) for x, y in zip(a, b)):
            problems.append(f"重算 ci95_normal 不一致：发布={a} 重算={b}")

    return {
        "ok": not problems,
        "problems": problems,
        "manifest_ok": manifest_check["ok"],
        "published_estimate": published["estimate"],
        "sampling_replay": {
            "method": design["sampling_method"],
            "N": design["population_size_N"],
            "n": design["sample_size_n"],
            "seed": design["seed"],
            "redrawn_matches_sample": replay_ok,
        },
    }
