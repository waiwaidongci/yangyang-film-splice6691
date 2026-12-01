"""审计运行目录的持久化与 manifest 维护。

目录结构由 :func:`init_run` 固定，之后框架（叶子总数、抽样参数与样本）
不可变。所有写入都经过临时文件原子替换，并刷新 ``manifest.json``，
回读时逐文件重新计算 SHA-256 核对。
"""
from __future__ import annotations

import os
import random

from . import SCHEMA_VERSION, METHOD_SRS_WOR
from .util import AuditError, append_jsonl, now_iso, read_json, read_jsonl, sha256_file, write_json

DESIGN = "design.json"
LEAVES = "leaves.json"
SAMPLE = "sample.json"
MERGE_MAP = "merge_map.json"
RECORDS = "records.jsonl"
RETURNS = "returns.jsonl"
ADJUDICATIONS = "adjudications.jsonl"
EVENTS = "events.jsonl"
ESTIMATE = "estimate.json"
MANIFEST = "manifest.json"

HASHED_ARTIFACTS = (
    DESIGN, LEAVES, SAMPLE, MERGE_MAP, RECORDS, RETURNS, ADJUDICATIONS, EVENTS, ESTIMATE,
)


def run_path(run_dir: str, name: str) -> str:
    return os.path.join(run_dir, name)


def init_run(run_dir: str, leaves, *, sample_size=None, sample_fraction=None, seed=None,
             tree_id="", tree_rule_ref="", actor="analyst", note=""):
    """创建运行目录并完成 SRSWOR 抽样。"""
    leaf_ids = [str(x) for x in leaves]
    if not leaf_ids:
        raise AuditError("剪枝树至少要有一个叶子。")
    if len(set(leaf_ids)) != len(leaf_ids):
        raise AuditError("叶子编号必须唯一。")
    n_leaves = len(leaf_ids)

    if (sample_size is None) == (sample_fraction is None):
        raise AuditError("sample_size 与 sample_fraction 必须且只能给出一个。")
    if sample_fraction is not None:
        if not 0 < sample_fraction <= 1:
            raise AuditError("sample_fraction 必须位于 (0, 1]。")
        sample_size = int(n_leaves * sample_fraction + 1e-12)
        sample_size = max(1, sample_size)
    sample_size = int(sample_size)
    if not 1 <= sample_size <= n_leaves:
        raise AuditError(f"入样叶子数 n 必须满足 1 <= n <= N（N={n_leaves}）。")

    rng = random.Random(seed)
    state_before = rng.getstate()
    drawn = rng.sample(leaf_ids, sample_size)  # 等概率不放回：每个 n 元子集概率相同
    rng_state_before = [state_before[0], list(state_before[1]), state_before[2]]
    state_after = rng.getstate()
    rng_state_after = [state_after[0], list(state_after[1]), state_after[2]]

    os.makedirs(run_dir, exist_ok=True)
    if os.listdir(run_dir):
        raise AuditError(f"运行目录非空，拒绝覆盖：{run_dir}")

    design = {
        "schema_version": SCHEMA_VERSION,
        "tree_id": tree_id,
        "tree_rule_ref": tree_rule_ref,
        "frame": "pruned_tree_leaves",
        "sampling_method": METHOD_SRS_WOR,
        "sampling_method_cn": "剪枝树叶子独立等概率不放回简单随机抽样",
        "population_size_N": n_leaves,
        "sample_size_n": sample_size,
        "sample_fraction_f": sample_size / n_leaves,
        "seed": seed,
        "rng": "python:random.Random.sample",
        "rng_state_before_draw": rng_state_before,
        "rng_state_after_draw": rng_state_after,
        "merge_rule": "晚到同缝记录按馆员确认的主编号 master_id 归并；未归并记录自成一条接缝",
        "weight_rule": "同一接缝只计一次，权重为至少一个叶子编号入样概率的倒数",
        "completeness_gate": "全部已领样叶子回传收齐、且无未裁定真值冲突才允许出估计",
        "created_at": now_iso(),
        "created_by": actor,
        "note": note,
    }
    leaf_doc = {"leaf_ids": leaf_ids}
    sample_doc = {
        "sampled_leaf_ids": drawn,
        "draw_order": list(range(1, len(drawn) + 1)),
        "selection_probability_per_leaf": sample_size / n_leaves,
        "drawn_at": now_iso(),
    }
    merge_doc = {"masters": {}, "updated_at": None, "updated_by": None}

    write_json(run_path(run_dir, DESIGN), design)
    write_json(run_path(run_dir, LEAVES), leaf_doc)
    write_json(run_path(run_dir, SAMPLE), sample_doc)
    write_json(run_path(run_dir, MERGE_MAP), merge_doc)
    for name in (RECORDS, RETURNS, ADJUDICATIONS):
        # 预建空的仅追加账本，保证 manifest 从一开始就登记全部产物。
        open(run_path(run_dir, name), "a", encoding="utf-8").close()
    append_jsonl(
        run_path(run_dir, EVENTS),
        {"event": "run_initialized", "at": design["created_at"], "actor": actor,
         "N": n_leaves, "n": sample_size, "seed": seed},
    )
    refresh_manifest(run_dir)
    return design


def load_design(run_dir: str):
    return read_json(run_path(run_dir, DESIGN))


def load_leaves(run_dir: str):
    return read_json(run_path(run_dir, LEAVES))["leaf_ids"]


def load_sample(run_dir: str):
    return read_json(run_path(run_dir, SAMPLE))


def load_merge_map(run_dir: str):
    return read_json(run_path(run_dir, MERGE_MAP))


def save_merge_map(run_dir: str, doc):
    write_json(run_path(run_dir, MERGE_MAP), doc)
    refresh_manifest(run_dir)


def load_records(run_dir: str):
    return read_jsonl(run_path(run_dir, RECORDS))


def load_returns(run_dir: str):
    return read_jsonl(run_path(run_dir, RETURNS))


def load_adjudications(run_dir: str):
    return read_jsonl(run_path(run_dir, ADJUDICATIONS))


def append_record(run_dir: str, doc):
    append_jsonl(run_path(run_dir, RECORDS), doc)
    refresh_manifest(run_dir)


def append_return(run_dir: str, doc):
    append_jsonl(run_path(run_dir, RETURNS), doc)
    refresh_manifest(run_dir)


def append_adjudication(run_dir: str, doc):
    append_jsonl(run_path(run_dir, ADJUDICATIONS), doc)
    refresh_manifest(run_dir)


def append_event(run_dir: str, doc):
    append_jsonl(run_path(run_dir, EVENTS), doc)
    refresh_manifest(run_dir)


def write_estimate(run_dir: str, doc):
    write_json(run_path(run_dir, ESTIMATE), doc)
    refresh_manifest(run_dir)


def refresh_manifest(run_dir: str) -> dict:
    files = {}
    for name in HASHED_ARTIFACTS:
        path = run_path(run_dir, name)
        if os.path.exists(path):
            files[name] = {"sha256": sha256_file(path), "bytes": os.path.getsize(path)}
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "run_dir": os.path.abspath(run_dir),
        "refreshed_at": now_iso(),
        "artifacts": files,
    }
    write_json(run_path(run_dir, MANIFEST), manifest)
    return manifest


def verify_manifest(run_dir: str) -> dict:
    manifest = read_json(run_path(run_dir, MANIFEST))
    problems = []
    for name, meta in manifest.get("artifacts", {}).items():
        path = run_path(run_dir, name)
        if not os.path.exists(path):
            problems.append(f"缺少产物：{name}")
            continue
        actual = sha256_file(path)
        if actual != meta["sha256"]:
            problems.append(f"哈希不一致：{name} 清单={meta['sha256'][:12]} 实际={actual[:12]}")
        if os.path.getsize(path) != meta["bytes"]:
            problems.append(f"字节数不一致：{name}")
    for name in HASHED_ARTIFACTS:
        if os.path.exists(run_path(run_dir, name)) and name not in manifest.get("artifacts", {}):
            problems.append(f"产物未登记：{name}")
    return {"ok": not problems, "problems": problems, "manifest": manifest}
