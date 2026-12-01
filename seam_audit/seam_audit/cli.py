"""命令行入口：python -I -m seam_audit <command>。"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__, store
from .domain import (
    adjudicate,
    build_context,
    collect_conflicts,
    confirm_merge,
    intake_records,
    submit_return,
)
from .estimator import produce_estimate, readback_verify
from .util import AuditError, GateBlockedError, read_json


def _load_rows(path: str):
    if path.endswith(".json"):
        data = read_json(path)
        if not isinstance(data, list):
            raise AuditError("JSON 输入必须是对象数组。")
        return data
    if path.endswith(".jsonl"):
        rows = []
        with open(path, "r", encoding="utf-8") as handle:
            for line_no, line in enumerate(handle, 1):
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        raise AuditError(f"{path} 第 {line_no} 行 JSON 非法：{exc}") from exc
        return rows
    raise AuditError("外部输入仅支持 .json 或 .jsonl。")


def _print(obj, as_json: bool = True):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_init(args):
    leaves_doc = read_json(args.leaves)
    leaves = leaves_doc["leaf_ids"] if isinstance(leaves_doc, dict) else leaves_doc
    design = store.init_run(
        args.run_dir, leaves,
        sample_size=args.sample_size, sample_fraction=args.sample_fraction,
        seed=args.seed, tree_id=args.tree_id, tree_rule_ref=args.tree_rule_ref,
        actor=args.actor, note=args.note,
    )
    _print({"ok": True, "run_dir": args.run_dir, "design": design})


def cmd_intake(args):
    rows = _load_rows(args.input)
    count = intake_records(args.run_dir, store, rows, actor=args.actor, source=args.source)
    _print({"ok": True, "ingested": count, "run_dir": args.run_dir})


def cmd_merge(args):
    rows = _load_rows(args.merges)
    accepted = 0
    for row in rows:
        confirm_merge(
            args.run_dir, store,
            master_id=str(row["master_id"]), record_ids=list(row["record_ids"]),
            actor=args.actor, basis=str(row["basis"]),
        )
        accepted += 1
    _print({"ok": True, "merges_confirmed": accepted})


def cmd_return(args):
    doc = submit_return(
        args.run_dir, store, leaf_id=args.leaf_id, missed=args.missed,
        voucher_ref=args.voucher_ref, actor=args.actor,
        evidence_sha256=args.evidence_sha256, note=args.note,
    )
    _print({"ok": True, "return": doc})


def cmd_adjudicate(args):
    doc = adjudicate(
        args.run_dir, store, conflict_id=args.conflict_id, missed=args.missed,
        actor=args.actor, rationale=args.rationale,
    )
    _print({"ok": True, "adjudication": doc})


def cmd_status(args):
    ctx = build_context(args.run_dir, store)
    conflicts = collect_conflicts(args.run_dir, store)
    _print({
        "ok": True,
        "ready_for_estimate": ctx["ready"],
        "blockers": ctx["blockers"],
        "sampled_leaf_ids": ctx["sampled_leaf_ids"],
        "missing_return_leaf_ids": ctx["missing_returns"],
        "open_conflicts": list(conflicts.values()),
        "seam_count": len(ctx["seams"]),
        "observed_seam_count": sum(1 for s in ctx["seams"] if s["observed"]),
        "seams": [{
            "master_id": s["master_id"],
            "record_ids": list(s["record_ids"]),
            "leaf_ids": s["leaf_ids"],
            "inclusion_probability": s["inclusion_probability"],
            "weight": s["weight"],
            "observed": s["observed"],
            "missed_indicator": s["indicator"],
            "verdict_source": s["verdict_source"],
        } for s in ctx["seams"]],
    })


def cmd_estimate(args):
    doc = produce_estimate(args.run_dir, store, actor=args.actor)
    _print({"ok": True, "estimate": doc["estimate"], "counts": doc["counts"],
            "gate": doc["gate"], "artifact": store.run_path(args.run_dir, store.ESTIMATE)})


def cmd_verify(args):
    result = readback_verify(args.run_dir, store)
    _print(result)
    if not result["ok"]:
        raise SystemExit(1)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python -I -m seam_audit",
        description="剪枝树叶子 SRSWOR 抽样、同缝归并与漏判接缝 HT 估计（仅标准库）",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="初始化运行目录并完成不放回抽样")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--leaves", required=True, help='JSON：["L1", ...] 或 {"leaf_ids": [...]}')
    p.add_argument("--sample-size", type=int)
    p.add_argument("--sample-fraction", type=float)
    p.add_argument("--seed", type=int)
    p.add_argument("--tree-id", default="")
    p.add_argument("--tree-rule-ref", default="")
    p.add_argument("--actor", default="analyst")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("intake", help="登记记录（含晚到同缝记录），框架外叶子拒绝")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--input", required=True, help=".json/.jsonl：record_id, leaf_id, master_id_hint?")
    p.add_argument("--source", required=True)
    p.add_argument("--actor", default="analyst")
    p.set_defaults(func=cmd_intake)

    p = sub.add_parser("merge", help="批量确认主编号归并及归并依据")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--merges", required=True, help=".json/.jsonl：master_id, record_ids, basis")
    p.add_argument("--actor", default="librarian")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("return", help="登记一张已领样叶子的回传与原凭据")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--leaf-id", required=True)
    p.add_argument("--missed", dest="missed", action="store_true", help="真值为漏判")
    p.add_argument("--not-missed", dest="missed", action="store_false", help="真值为未漏判")
    p.set_defaults(missed=True)
    p.add_argument("--voucher-ref", required=True)
    p.add_argument("--evidence-sha256")
    p.add_argument("--note", default="")
    p.add_argument("--actor", default="scanner")
    p.set_defaults(func=cmd_return)

    p = sub.add_parser("adjudicate", help="馆员裁定并发回传冲突")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--conflict-id", required=True)
    p.add_argument("--missed", dest="missed", action="store_true")
    p.add_argument("--not-missed", dest="missed", action="store_false")
    p.set_defaults(missed=True)
    p.add_argument("--rationale", required=True)
    p.add_argument("--actor", default="librarian")
    p.set_defaults(func=cmd_adjudicate)

    p = sub.add_parser("status", help="查看回传缺口、冲突与每条接缝权重")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("estimate", help="门禁通过后发布 HT 估计")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--actor", default="analyst")
    p.set_defaults(func=cmd_estimate)

    p = sub.add_parser("verify", help="回读：哈希、抽样重放、归并依据与数值重算")
    p.add_argument("--run-dir", required=True)
    p.set_defaults(func=cmd_verify)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
    except GateBlockedError as exc:
        print(json.dumps({"ok": False, "gate_blocked": exc.args[0]}, ensure_ascii=False, indent=2),
              file=sys.stderr)
        return 2
    except AuditError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
