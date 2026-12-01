"""记录归并、回传裁定与接缝级推断状态。"""
from __future__ import annotations

from dataclasses import dataclass, field

from .sampling import union_leaf_inclusion_probability
from .util import AuditError, check_id, now_iso


@dataclass(frozen=True)
class Seam:
    master_id: str
    record_ids: tuple[str, ...]
    leaf_set: frozenset
    inclusion_probability: float
    weight: float
    observed: bool
    indicator: int | None
    verdict_source: str
    conflict_id: str | None = None
    weighted_indicator: float = 0.0


def assert_frame_leaf(leaf_id: str, frame_leaves) -> None:
    if leaf_id not in frame_leaves:
        raise AuditError(f"叶子 {leaf_id} 不在初始化框架内，框架冻结后不得新增。")


def intake_records(run_dir, store, rows, *, actor: str, source: str):
    """登记原始记录。晚到记录走同一入口，幂等键为 record_id。"""
    frame = set(store.load_leaves(run_dir))
    existing = {row["record_id"] for row in store.load_records(run_dir)}
    accepted = 0
    for row in rows:
        record_id = check_id(str(row.get("record_id", "")), "record_id")
        leaf_id = check_id(str(row.get("leaf_id", "")), "leaf_id")
        if leaf_id not in frame:
            raise AuditError(f"记录 {record_id} 的叶子 {leaf_id} 不在剪枝树框架内。")
        if record_id in existing:
            raise AuditError(f"record_id 重复：{record_id}（晚到记录也不得复用原编号）。")
        master_hint = row.get("master_id_hint")
        if master_hint is not None:
            check_id(str(master_hint), "master_id_hint")
        doc = {
            "record_id": record_id,
            "leaf_id": leaf_id,
            "master_id_hint": None if master_hint is None else str(master_hint),
            "source": source,
            "received_at": row.get("received_at") or "",
            "ingested_at": now_iso(),
            "actor": actor,
        }
        store.append_record(run_dir, doc)
        store.append_event(run_dir, {
            "event": "record_ingested", "at": doc["ingested_at"], "actor": actor,
            "record_id": record_id, "leaf_id": leaf_id, "late": bool(doc["received_at"]),
            "source": source,
        })
        existing.add(record_id)
        accepted += 1
    return accepted


def confirm_merge(run_dir, store, *, master_id: str, record_ids, actor: str, basis: str):
    """馆员确认同一接缝的主编号归并；未列入的记录默认自成接缝。"""
    master_id = check_id(master_id, "master_id")
    if not isinstance(record_ids, list) or not record_ids:
        raise AuditError("record_ids 必须是非空数组。")
    record_ids = [check_id(str(x), "record_id") for x in record_ids]
    if len(set(record_ids)) != len(record_ids):
        raise AuditError("归并记录列表内存在重复编号。")
    known = {row["record_id"]: row for row in store.load_records(run_dir)}
    missing = [x for x in record_ids if x not in known]
    if missing:
        raise AuditError(f"归并依据引用了不存在的记录：{', '.join(missing)}")
    if not basis or not str(basis).strip():
        raise AuditError("必须填写归并依据 basis，便于回读核对。")

    merge_doc = store.load_merge_map(run_dir)
    masters = merge_doc["masters"]
    # 一个记录只能归属于一个主编号。
    for other_id, other in masters.items():
        conflict = sorted(set(record_ids) & set(other["record_ids"]))
        if conflict and other_id != master_id:
            raise AuditError(f"记录 {', '.join(conflict)} 已归并到主编号 {other_id}。")

    merged_leaves = sorted({known[r]["leaf_id"] for r in record_ids})
    previous = masters.get(master_id, {})
    confirmed_at = now_iso()
    masters[master_id] = {
        "record_ids": sorted(set(previous.get("record_ids", []) + record_ids)),
        "leaf_ids": merged_leaves,
        "basis": str(basis).strip(),
        "confirmed_by": actor,
        "confirmed_at": confirmed_at,
        "history": previous.get("history", []) + [{
            "added_record_ids": record_ids,
            "leaf_ids": merged_leaves,
            "basis": str(basis).strip(),
            "confirmed_by": actor,
        }],
    }
    merge_doc["updated_at"] = confirmed_at
    merge_doc["updated_by"] = actor
    store.save_merge_map(run_dir, merge_doc)
    store.append_event(run_dir, {
        "event": "merge_confirmed", "at": confirmed_at, "actor": actor,
        "master_id": master_id, "record_ids": record_ids, "leaf_ids": merged_leaves,
        "basis": str(basis).strip(),
    })
    return masters[master_id]


def submit_return(run_dir, store, *, leaf_id: str, missed: bool, voucher_ref: str,
                  actor: str, evidence_sha256: str | None = None, note: str = ""):
    """登记一张已领样叶子的回传；同一叶子可并发多次回传。"""
    leaf_id = check_id(leaf_id, "leaf_id")
    sampled = set(store.load_sample(run_dir)["sampled_leaf_ids"])
    if leaf_id not in sampled:
        raise AuditError(f"叶子 {leaf_id} 不在已领样清单内，拒绝登记回传。")
    if not isinstance(missed, bool):
        raise AuditError("missed 必须是布尔真值。")
    if not voucher_ref or not str(voucher_ref).strip():
        raise AuditError("必须回传原凭据引用 voucher_ref。")
    doc = {
        "return_id": f"RT-{leaf_id}-{len(store.load_returns(run_dir)) + 1:04d}",
        "leaf_id": leaf_id,
        "missed": missed,
        "voucher_ref": str(voucher_ref).strip(),
        "evidence_sha256": evidence_sha256,
        "actor": actor,
        "note": note,
        "received_at": now_iso(),
    }
    store.append_return(run_dir, doc)
    store.append_event(run_dir, {
        "event": "return_received", "at": doc["received_at"], "actor": actor,
        "leaf_id": leaf_id, "missed": missed, "voucher_ref": doc["voucher_ref"],
        "return_id": doc["return_id"],
    })
    return doc


def adjudicate(run_dir, store, *, conflict_id: str, missed: bool, actor: str, rationale: str):
    """馆员对并发回传真值冲突下最终结论。"""
    open_conflicts = collect_conflicts(run_dir, store)
    if conflict_id not in open_conflicts:
        raise AuditError(f"没有处于待裁定状态的冲突：{conflict_id}")
    if not isinstance(missed, bool):
        raise AuditError("missed 必须是布尔真值。")
    if not rationale or not str(rationale).strip():
        raise AuditError("裁定必须填写 rationale。")
    conflict = open_conflicts[conflict_id]
    doc = {
        "conflict_id": conflict_id,
        "master_id": conflict["master_id"],
        "final_missed": missed,
        "decided_by": actor,
        "rationale": str(rationale).strip(),
        "decided_at": now_iso(),
        "return_ids": conflict["return_ids"],
    }
    store.append_adjudication(run_dir, doc)
    store.append_event(run_dir, {
        "event": "conflict_adjudicated", "at": doc["decided_at"], "actor": actor,
        **{k: doc[k] for k in ("conflict_id", "master_id", "final_missed", "rationale")},
    })
    return doc


def _build_seams(run_dir, store):
    design = store.load_design(run_dir)
    n, population = design["sample_size_n"], design["population_size_N"]
    sampled = set(store.load_sample(run_dir)["sampled_leaf_ids"])
    records = store.load_records(run_dir)
    merge_doc = store.load_merge_map(run_dir)
    masters = merge_doc.get("masters", {})

    assigned = {}
    for master_id, doc in masters.items():
        for record_id in doc["record_ids"]:
            if record_id in assigned:
                raise AuditError(f"记录 {record_id} 被多个主编号归并。")
            assigned[record_id] = master_id

    grouped: dict[str, list[dict]] = {}
    for record in records:
        master_id = assigned.get(record["record_id"], record["record_id"])
        grouped.setdefault(master_id, []).append(record)

    returns_by_leaf: dict[str, list[dict]] = {}
    for doc in store.load_returns(run_dir):
        returns_by_leaf.setdefault(doc["leaf_id"], []).append(doc)
    adj_by_conflict = {doc["conflict_id"]: doc for doc in store.load_adjudications(run_dir)}

    seams = []
    conflicts = {}
    for master_id in sorted(grouped):
        members = grouped[master_id]
        leaf_set = frozenset(row["leaf_id"] for row in members)
        pi = union_leaf_inclusion_probability(len(leaf_set), n, population)
        observed_leaves = leaf_set & sampled
        observed = bool(observed_leaves)
        relevant_returns = []
        for leaf_id in sorted(observed_leaves):
            relevant_returns.extend(returns_by_leaf.get(leaf_id, []))
        verdicts = {bool(doc["missed"]) for doc in relevant_returns}
        conflict_id = f"CF-{master_id}"
        indicator = None
        source = "not_observed"
        open_conflict = len(verdicts) > 1 and conflict_id not in adj_by_conflict
        if observed:
            if len(verdicts) == 1:
                indicator = 1 if True in verdicts else 0
                source = "return_unanimous"
            elif len(verdicts) > 1:
                if conflict_id in adj_by_conflict:
                    indicator = 1 if adj_by_conflict[conflict_id]["final_missed"] else 0
                    source = "librarian_adjudication"
                else:
                    source = "conflict_pending"
                    conflicts[conflict_id] = {
                        "conflict_id": conflict_id,
                        "master_id": master_id,
                        "leaf_ids": sorted(observed_leaves),
                        "return_ids": [doc["return_id"] for doc in relevant_returns],
                        "verdicts": sorted(verdicts),
                    }
            else:
                source = "awaiting_returns"
        seams.append({
            "master_id": master_id,
            "record_ids": tuple(sorted(row["record_id"] for row in members)),
            "leaf_set": leaf_set,
            "leaf_ids": sorted(leaf_set),
            "inclusion_probability": pi,
            "weight": 1.0 / pi,
            "observed": observed,
            "observed_leaf_ids": sorted(observed_leaves),
            "indicator": indicator,
            "verdict_source": source,
            "conflict_id": conflict_id if (open_conflict or conflict_id in adj_by_conflict) else None,
            "weighted_indicator": (1.0 / pi) if indicator == 1 else 0.0,
            "merge_basis": masters.get(master_id, {}).get("basis", "未归并：记录自成接缝"),
        })
    return seams, conflicts, returns_by_leaf


def collect_conflicts(run_dir, store):
    _, conflicts, _ = _build_seams(run_dir, store)
    return conflicts


def build_context(run_dir, store):
    design = store.load_design(run_dir)
    sampled = store.load_sample(run_dir)["sampled_leaf_ids"]
    seams, conflicts, returns_by_leaf = _build_seams(run_dir, store)
    missing_returns = sorted(leaf_id for leaf_id in sampled if not returns_by_leaf.get(leaf_id))
    blockers = []
    if missing_returns:
        blockers.append({"type": "missing_returns", "leaf_ids": missing_returns})
    if conflicts:
        blockers.append({"type": "open_conflicts", "conflict_ids": sorted(conflicts)})
    return {
        "design": design,
        "sampled_leaf_ids": sampled,
        "seams": seams,
        "open_conflicts": conflicts,
        "missing_returns": missing_returns,
        "blockers": blockers,
        "ready": not blockers,
    }
