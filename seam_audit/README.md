# seam_audit 留样漏判接缝抽检工具

按剪枝分类树的叶子做**独立等概率不放回（SRSWOR）**抽样，登记样照凭据回传，
按馆员确认的主编号归并同缝记录，用 Horvitz–Thompson（HT）估计本批留样中
漏判的接缝总数，并保留可回读核对的完整审计产物。仅依赖 Python 3.10+ 标准库。

## 设计规则与对应实现

| 业务规则 | 实现位置 |
|---|---|
| 各叶独立等概率、不放回抽样 | `store.init_run` → `random.Random.sample`，保存抽前/抽后 RNG 状态与种子 |
| 样照按原凭据回传 | `domain.submit_return`，强制 `voucher_ref`，可选凭据 SHA-256 |
| 晚到同缝记录按主编号归并，同一接缝只计一次 | `domain.confirm_merge` + `domain._build_seams`，归并必须填 `basis` |
| 至少一个编号入样的概率倒数加权 | `sampling.union_leaf_inclusion_probability`，`π=1-C(N-k,n)/C(N,n)`，权重 `1/π` |
| 已领样回传收齐才出估计 | `estimator.produce_estimate` 门禁，缺回传时退出码 2 |
| 并发回传真值冲突等馆员裁定 | `domain.collect_conflicts` / `adjudicate`，未裁定门禁不放行 |
| 回读可核对原抽法与归并依据 | `estimator.readback_verify`：RNG 重放、哈希、归并引用、数值重算 |

## 运行目录产物

每次 `init` 在一个**新建空目录**内生成，之后抽样框架冻结：

```
design.json        抽样方法、N、n、种子、RNG 状态、权重与门禁规则
leaves.json        冻结的剪枝树叶子框架
sample.json        入样叶子与每叶入样概率 n/N
merge_map.json     馆员确认的主编号 → 记录/叶子、归并依据与历史
records.jsonl      原始记录（含晚到标记），仅追加
returns.jsonl      回传凭据，仅追加；同一叶子可多条（并发冲突）
adjudications.jsonl 馆员冲突裁定，仅追加
events.jsonl       全流程事件日志，仅追加
estimate.json      门禁通过后的估计、公式、逐缝权重与门禁快照
manifest.json      上述每个产物的 SHA-256 与字节数
```

所有写入走临时文件原子替换；任何产物被改动，`verify` 的哈希核对即失败。

## 命令（隔离模式，外部数据只通过路径传入）

```bash
# 代码目录与数据目录分离；-I 保证不会从数据目录加载任何 .py
python -I /path/to/seam_audit/run_audit.py init \
  --run-dir /data/runs/audit-001 --leaves /data/inputs/leaves.json \
  --sample-size 5 --seed 14 --tree-id tree-F38 --actor analyst

python -I run_audit.py intake  --run-dir <run> --input records.json  --source batch.csv --actor analyst
python -I run_audit.py merge   --run-dir <run> --merges merges.json --actor librarian
python -I run_audit.py return  --run-dir <run> --leaf-id L04 --missed --voucher-ref voucher://... --actor scanner-1
python -I run_audit.py adjudicate --run-dir <run> --conflict-id CF-SEAM-B --missed --actor librarian --rationale "..."
python -I run_audit.py status   --run-dir <run>
python -I run_audit.py estimate --run-dir <run> --actor analyst
python -I run_audit.py verify   --run-dir <run>
```

`--sample-size` 与 `--sample-fraction` 二选一。输入支持 `.json`/`.jsonl`。
门禁未通过（缺回传或冲突未裁定）时 `estimate` 以退出码 2 返回结构化原因。

## 统计学口径（重要）

- **点估计无偏**：HT 总量 `τ̂ = Σ y_k/π_k`，`y_k` 为漏判 0/1 指示，
  未入样缝贡献为 0。SRSWOR 下全枚举与蒙特卡洛均验证无偏（见测试）。
- **接缝入样概率**：一条缝覆盖 `k` 个叶子时，至少一个入样的概率
  `π_k = 1 − C(N−k,n)/C(N,n)`；当 `n+k>N` 时 `π=1`、权重为 1。
- **方差**：报告 Sen–Yates–Grundy（SYG）样本方差与二项工作方差。
  在单叶等大小单元的经典 SRSWOR 下 SYG 严格设计无偏；但本场景的接缝是
  **跨叶、大小不等的簇单元**，模拟显示 SYG 倾向低估真实设计方差，
  标称 95% 正态区间的实际覆盖可能低于 95%。`estimate.json` 的
  `inference_caveats` 会随结果显式提示，区间须结合点估计谨慎解读，
  不得对外宣称严格 95% 覆盖。
- 未入样接缝的真值在抽样审计下本质未知，因此工具不伪造“精确总体方差”，
  只报告可由样本与已知框架计算的量。

## 测试

```bash
cd /path/to/seam_audit
python -I -m unittest discover -s tests -v
```

包含：入样/联合概率的全枚举核对、HT 无偏性（全枚举 + 蒙特卡洛）、
单叶设计下 SYG 严格无偏、簇设计下 SYG 低估与覆盖不足的固化测试、
门禁拦截、冲突裁定、框架冻结、归并唯一性与 manifest 篡改检测。
