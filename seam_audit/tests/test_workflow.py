"""概率公式与整流程单元测试，只用标准库：python -I -m unittest -v。"""
import _bootstrap  # noqa: F401  -I 模式路径引导
import os
import shutil
import tempfile
import unittest
from itertools import combinations

from seam_audit import store
from seam_audit.domain import build_context, confirm_merge, intake_records, submit_return, adjudicate
from seam_audit.estimator import produce_estimate, readback_verify
from seam_audit.sampling import (
    leaf_inclusion_probability,
    leaf_pair_inclusion_probability,
    pair_joint_inclusion,
    union_leaf_inclusion_probability,
)
from seam_audit.util import GateBlockedError


class ProbabilityTests(unittest.TestCase):
    def test_leaf_inclusion(self):
        self.assertAlmostEqual(leaf_inclusion_probability(3, 10), 0.3)
        self.assertAlmostEqual(leaf_pair_inclusion_probability(3, 10), 3 * 2 / (10 * 9))
        self.assertEqual(leaf_pair_inclusion_probability(1, 10), 0.0)

    def test_union_probability_matches_enumeration(self):
        n, population = 4, 10
        for k in range(1, 9):
            # 枚举所有 n 元子集，统计与固定 k 叶子集合相交的比例。
            fixed = set(range(k))
            hits = 0
            total = 0
            for subset in combinations(range(population), n):
                total += 1
                if fixed & set(subset):
                    hits += 1
            self.assertAlmostEqual(hits / total, union_leaf_inclusion_probability(k, n, population))

    def test_pair_joint_matches_enumeration(self):
        n, population = 3, 8
        # A={0,1}, B={2}，不相交
        hits = total = 0
        for subset in combinations(range(population), n):
            s = set(subset)
            total += 1
            if s & {0, 1} and s & {2}:
                hits += 1
        self.assertAlmostEqual(
            hits / total,
            pair_joint_inclusion(2, 1, 0, n, population),
        )
        # A={0,1}, B={1,2}，交集叶子 1
        hits = total = 0
        for subset in combinations(range(population), n):
            s = set(subset)
            total += 1
            if s & {0, 1} and s & {1, 2}:
                hits += 1
        self.assertAlmostEqual(
            hits / total,
            pair_joint_inclusion(2, 2, 1, n, population),
        )

    def test_certain_inclusion_weight_one(self):
        self.assertEqual(union_leaf_inclusion_probability(9, 2, 10), 1.0)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seam-audit-test-")
        self.run_dir = os.path.join(self.tmp, "run")
        leaves = [f"L{i}" for i in range(1, 11)]
        store.init_run(self.run_dir, leaves, sample_size=4, seed=20261201,
                       tree_id="tree-demo", actor="tester")
        self.sample = store.load_sample(self.run_dir)["sampled_leaf_ids"]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _records(self):
        # 每条叶子一条记录；L1/L2 是同一接缝（晚到记录），L3 自成缝。
        rows = [{"record_id": f"R{i}", "leaf_id": f"L{i}"} for i in range(1, 11)]
        rows[1]["received_at"] = "2026-12-01T10:00:00Z"
        return rows

    def test_gate_blocks_until_returns_complete(self):
        intake_records(self.run_dir, store, self._records(), actor="a", source="batch.csv")
        confirm_merge(self.run_dir, store, master_id="M-L1-L2",
                      record_ids=["R1", "R2"], actor="librarian",
                      basis="同一张胶片边缘接缝，馆员工单 CF-2026-01")
        with self.assertRaises(GateBlockedError):
            produce_estimate(self.run_dir, store, actor="a")
        ctx = build_context(self.run_dir, store)
        self.assertEqual(len(ctx["missing_returns"]), 4)
        self.assertFalse(ctx["ready"])

    def test_full_flow_conflict_adjudication_and_readback(self):
        intake_records(self.run_dir, store, self._records(), actor="a", source="batch.csv")
        confirm_merge(self.run_dir, store, master_id="M-L1-L2",
                      record_ids=["R1", "R2"], actor="librarian",
                      basis="同一张胶片边缘接缝，馆员工单 CF-2026-01")

        sampled = self.sample
        # 全部回传漏判：跨叶归并缝只计一次，但与其余入样缝权重不同，SYG 方差为正。
        for leaf_id in sampled:
            submit_return(self.run_dir, store, leaf_id=leaf_id, missed=True,
                          voucher_ref=f"voucher://{leaf_id}.jpg", actor="scanner",
                          evidence_sha256="0" * 64)
        if {"L1", "L2"} <= set(sampled):
            submit_return(self.run_dir, store, leaf_id="L2", missed=False,
                          voucher_ref="voucher://L2-reread.jpg", actor="scanner2")
            ctx = build_context(self.run_dir, store)
            self.assertIn("CF-M-L1-L2", ctx["open_conflicts"])
            adjudicate(self.run_dir, store, conflict_id="CF-M-L1-L2",
                       missed=True, actor="librarian",
                       rationale="比对原胶片与两张凭据，确认初次判读漏判。")

        ctx = build_context(self.run_dir, store)
        self.assertTrue(ctx["ready"], ctx["blockers"])
        doc = produce_estimate(self.run_dir, store, actor="analyst")
        self.assertGreaterEqual(doc["estimate"]["missed_seam_total_ht"],
                                doc["counts"]["observed_missed_seams"])
        # 入样接缝多于一条且权重不全相同，SYG 方差严格为正；n=1 等退化情形才可能为 0。
        self.assertGreater(doc["estimate"]["standard_error"], 0.0)
        lower, upper = doc["estimate"]["ci95_normal"]
        self.assertGreaterEqual(lower, 0)
        self.assertLessEqual(upper, doc["counts"]["total_seams"] + 1e-12)

        # 同缝只计一次：M-L1-L2 在接缝列表中只有一行。
        masters = [row["master_id"] for row in doc["seams"]]
        self.assertEqual(len(masters), len(set(masters)))
        self.assertIn("M-L1-L2", masters)

        result = readback_verify(self.run_dir, store)
        self.assertTrue(result["ok"], result["problems"])
        self.assertTrue(result["sampling_replay"]["redrawn_matches_sample"])

    def test_frozen_frame_rejects_unknown_leaf(self):
        with self.assertRaises(Exception):
            intake_records(self.run_dir, store,
                           [{"record_id": "RX", "leaf_id": "L999"}],
                           actor="a", source="late.jsonl")

    def test_manifest_detects_tampering(self):
        intake_records(self.run_dir, store, self._records(), actor="a", source="batch.csv")
        path = store.run_path(self.run_dir, store.RECORDS)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n")
        result = store.verify_manifest(self.run_dir)
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
