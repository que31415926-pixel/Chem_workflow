# opskit：只读运维小工具集

这趟实验里，每个阶段都在重新写一遍“只读运维工具”：逐作业 QC、作业状态扫描、偏差登记、外部 agent 产物的合规检查。opskit 把这些工具沉淀成**通用、不含课题数据**的组件。

- 只用 Python 3.9+ 标准库，不依赖 ChemFlow，也不需要安装。整个目录可以直接拷到 macOS 自带的 `python3` 或 Linux 服务器上运行。
- 课题相关的内容（阈值 spec、CONSTRAINTS、偏差登记、期望时长）都放在**私有**仓库。本目录只有工具、合成测试夹具和通用示例。

## 设计原则

1. **只读**。工具不写作业目录，不改标志文件，不发信号，不杀进程。唯一的输出是调用者指定的文件（stdout、`--out`、登记文件）。输出路径落在作业目录或 JOBS_ROOT 里面时，工具拒绝执行（退出码 2）。按 R4 §4.1，这属于 **Class 1 只读观察**：K4 运行期间可以上线，回滚只需停掉 cron。
2. **不阻塞**。`verdict`、`state`、`overdue` 都只是报告，不推进也不阻塞任何流程。推进与否仍按冻结方案和常设授权来定。
3. **科学阈值不设默认值**（K-01）。虚频阈值、T1 上限、温度容差、目标版本这些值一律来自外部 spec 文件。缺少必需字段时退出码为 2；缺少需要核对的观测值时结论为 `indeterminate`。spec 里要写 `source_ref`（比如 `R-K4-01 §4.1(3)`），qc.json 会记下 spec 的 sha256。
4. **可追溯**。qc.json 里有工具自身、spec 和日志三者的 sha256。偏差登记用累积 sha256 链防止改写。constraints 头行带 sha256 和 version。
5. 运维参数（stale 小时数、overdue 倍数、目录布局）不属于科学判据，可以有默认值，也都能改。

| 工具 | 用途 | 对应经验条目 | R4 最小集合 |
|---|---|---|---|
| `orca_qc.py` | 只读逐作业 QC（ORCA 6.x） | A-06、A-07、A-08、A-10、K-01、K-07 | M3 |
| `lane_status.py` | 只读 task 级作业状态扫描，写 status.json 和心跳 | H-10、H-11 | M2 |
| `deviations.py` | 偏差（DR）append-only 登记，以及“当前有效偏差”视图 | B-04、B-05 | M5 |
| `constraints_scan.py` | 给 prompt 加 CONSTRAINTS 头行，并扫描外部 agent 产物里的禁用模式 | H-03（J-01） | M1 |

---

## 1. orca_qc.py：只读逐作业 QC

```bash
python3 orca_qc.py JOBDIR --spec qc_spec.json [--out qc.json] [--expect-imag 0|1] [--expect-T 323.15]
python3 orca_qc.py --log path/to/job.out --spec qc_spec.json --expect-imag 1
```

JOBDIR 模式只在目录第一层找 `*.out` 和 `*.log`。找到多个时，只保留带 ORCA 横幅的文件；仍然多于一个就退出码 2，请改用 `--log` 指定，工具不去猜。

**spec（JSON）**，示例见 `examples/qc_spec.example.json`，其中的数值只是格式示例：

| 字段 | 必需 | 含义 |
|---|---|---|
| `spec_id` | 是 | spec 标识 |
| `source_ref` | 是 | 阈值出处，例如 `R-K4-01 §4.1(3)` |
| `imag_threshold_cm1` | 是 | 正数。ν ≤ −阈值记为 `hard_imaginary`；−阈值 < ν < 0 记为 `soft_negative`，单列 |
| `temperature_tol_K` | 是 | 温度核对容差 |
| `t1_max` | 否 | T1 上限 |
| `expected_engine_version` | 否 | 例如 `6.1`，可以匹配 `6.1` 和 `6.1.x` |
| `temperature_K` | 否 | 计划温度。也可以用 `--expect-T` 给出；两者都给且不一致时退出码 2 |
| `pressure_atm` | 否 | 计划压力。比较精度取 ORCA 打印位数的半个单位，这是格式精度，不是科学容差 |

**解析内容**（只读，流式读取）包括：程序版本；`ORCA TERMINATED NORMALLY`；优化收敛（规则见下）；最后一个 `FINAL SINGLE POINT ENERGY`；最后一个 `VIBRATIONAL FREQUENCIES` 块，按 spec 分类为 hard/soft/零/正；最后一个热化学块里的 Temperature、Pressure、G-E(el) 和 Final Gibbs free energy；T1 diagnostic；⟨S²⟩，以及它与多重度给出的 S(S+1) 之差；稳定性分析结论；是否出现 `IRC PATH SUMMARY`；DLPNO 分量 E(0)、E(CORR)(corrected)、Triples Correction (T)、E(CCSD(T))。

**收敛规则**（A-08）：
- 遇到 `GEOMETRY OPTIMIZATION CYCLE 1` 就开始一个新块，状态重置。
- `THE OPTIMIZATION HAS CONVERGED` 记为收敛；不区分大小写的 `did not converge` 或 `has not converged` 记为未收敛。
- 结论取最后一个事件。
- 报告优化块个数和最后一块的循环数。
- 最后一块里没有任何收敛语句时，判为 fail。

**checks 与 verdict**：每项检查的 status 取 `pass|fail|warn|n/a` 之一，`required` 标明该项是否必须能核对。
- verdict = `fail`：任何一项 fail。
- verdict = `indeterminate`：没有 fail，但有 required 的检查是 n/a，比如给了 `--expect-imag` 却没有频率块，或者命令行给了 `--expect-T` 却没有热化学块。
- 其余情况为 `pass`。
- 软负频、稳定性不是 stable 记为 `warn`，不影响 pass。

退出码：0 pass，1 fail，2 输入或 spec 错误，3 indeterminate。

## 2. lane_status.py：只读 task 级状态扫描

```bash
python3 lane_status.py --root /data/jobs --node node83 \
    --state-file /data/opsstatus/status.json --out /data/opsstatus/status.json \
    [--expect expected_hours.json] [--stale-hours 6] [--overdue-factor 1.6] \
    [--layout lane_layout.json] [--scratch /scratch]
```

**默认布局**与现有 lane 一致，可以用 `--layout` 覆盖，见 `examples/lane_layout.example.json`：
- 步骤目录为 `JOBS_ROOT/<job>/<NN_step>/`，里面的标志文件有 `START`、`END`、`DONE`、`FAILED`、`WAITING`；
- 作业完成时写 `<job>/JOB_DONE`；
- 每个步骤取最新的 `*.out`，读末尾 4 KB。

**状态判定**，按优先级从高到低：

| state | 条件 |
|---|---|
| failed | 有 `FAILED`，或者 .out 末尾含 `aborting` / `error termination` 且没有 `ORCA TERMINATED NORMALLY` |
| done | 有 `DONE`；或者有 `END` 且 .out 正常结束（hint 会注明“END without DONE flag”） |
| unknown | 有 `END`，但没有 DONE/FAILED，也没有正常结束，需要人工看 |
| stale | 有 START 无 END，且最新 .out 超过 `--stale-hours` 小时没有更新（没有 .out 时看 START 的时间） |
| running | 有 START 无 END，且未超时 |
| waiting | 只有 `WAITING`。旧 run_job 留下的 WAITING 没有意义，所以一旦有 START 就忽略 WAITING |
| queued | 没有任何标志文件 |

- `age_h`：从 START 到 END（已结束）或到现在（未结束）的小时数。
- `expected_h`：取自 `--expect` 文件，格式为 `{"<job>/<step>" 或 glob: 小时}`，精确匹配优先，其次按文件里的顺序匹配 glob。
- `overdue`：只对 running/stale 计算，条件是 `age_h > overdue_factor × expected_h`。
- 时间一律用 UTC ISO 8601（带 Z），取自文件 mtime（epoch），与服务器本地时区无关。
- 心跳：`heartbeat_seq` = state-file 里的值 + 1。state-file 缺失或损坏时从 1 开始，并在 `warnings` 里写明原因。
- `changes_since_prev` 列出与上一次相比状态或 overdue 有变化的步骤。
- `host_free_mem_gb` 取 `/proc/meminfo` 的 MemAvailable（GiB），macOS 上为 null；`scratch_free_gb` 来自 `shutil.disk_usage`。
- 输出用临时文件加 `os.replace` 原子写入，`--state-file` 和 `--out` 可以是同一个文件。

**告警不在本工具里**（按 M2 的设计）。兜底任务读取 status.json，出现以下任一情况时推送：
- `ts_utc` 超过 30 min 没有更新（心跳中断）；
- `counts.failed > 0`、`stale > 0` 或 `unknown > 0`；
- 有步骤 `overdue = true`；
- `changes_since_prev` 里出现 `to: failed`。

### 在服务器上用 cron 每 5 分钟运行

cron 本身不挂在终端上，所以不需要 nohup。但一定要把输出重定向，并用 `flock -n` 防止上一轮还没跑完时下一轮又启动。

```cron
# m h dom mon dow  command        （服务器本地时区无所谓：*/5 与时区无关，status.json 内一律 UTC）
*/5 * * * * /usr/bin/flock -n /tmp/lane_status.lock /usr/bin/python3 /opt/opskit/lane_status.py --root /data/jobs --node node83 --state-file /data/opsstatus/status.json --out /data/opsstatus/status.json --expect /data/opsstatus/expected_hours.json >>/data/opsstatus/lane_status.cron.log 2>&1 </dev/null
```

- 安装前先备份现有 crontab：`crontab -l > ~/crontab.bak.$(date -u +%Y%m%dT%H%MZ)`，再用 `crontab -e` 追加上面这一行。不要用 `crontab file` 整体覆盖。
- 通过 ssh 远程手动跑一次时，后台命令要整体写成 nohup 形式，否则 ssh 会挂住：
  `ssh node83 'nohup /usr/bin/python3 /opt/opskit/lane_status.py ... >/dev/null 2>&1 </dev/null &'`
- status 目录必须放在 JOBS_ROOT 之外，工具会拒绝写进 JOBS_ROOT。
- 上线流程（R4 §4.3，Class 1）：先与人工检查并行影子运行 24 h，逐条对照一致后再作为主监控。回滚只需注释掉这一行 cron，不留任何残留。

## 3. deviations.py：偏差 append-only 登记

登记文件为 JSON Lines（一行一条，不依赖 YAML），字段顺序固定：

```json
{"id": "DR-K4-0007", "ts_utc": "2026-12-02T03:04:05Z", "stage": "K4", "tier": "B",
 "rule_ref": "R-K4-01 §4.1(3)", "change": "...", "quantified_impact": "...",
 "science_changed": false, "decided_by": "claude", "status": "proposed", "supersedes": []}
```

```bash
# 追加：id（DR-<stage>-NNNN，按 stage 递增）和 ts_utc 自动生成；status 默认 proposed
python3 deviations.py add --file ops/deviations.jsonl --stage K4 --tier A \
    --rule-ref "RUNBOOK §2" --change "并行核数 16→12" --impact "墙钟约 +25%，不改计算内容" \
    --science-changed false --decided-by claude --status active
python3 deviations.py add --file ops/deviations.jsonl --json @entry.json

python3 deviations.py validate  --file ops/deviations.jsonl
python3 deviations.py effective --file ops/deviations.jsonl --stage K4 [--out effective_K4.md]
python3 deviations.py pending   --file ops/deviations.jsonl --soft-timeout-h 12 [--json]
```

- **只追加**：`add` 加锁（flock）后先校验整个登记文件，有问题就拒绝追加。通过后追加一行，fsync，再回读，确认最后一行和链头都一致。
- **防改写**：同目录有一个 `.<stem>.chain` 文件（对应 `deviations.jsonl` 就是 `.deviations.chain`），每行存一个累积 sha256：`h_i = sha256(h_{i-1} + "\n" + line_i)`。`validate` 会重算整条链，历史行被改、行被删、或有人绕过本工具手工追加，都会报错。
- **validate 规则**：
  - id 唯一，格式为 `DR-<stage>-NNNN`，且与 stage 一致；
  - ts_utc 单调不减；
  - supersedes 只能引用更早的条目；
  - tier C 在 status ≠ proposed 时必须 `decided_by=user`；
  - 对 tier C 条目作出批准或拒绝的条目也必须 `decided_by=user`；
  - `science_changed=true` 的条目不能是 tier A；
  - `rejected` 只能针对 proposed 条目。
- **在只追加的前提下怎样记录决定**：
  - 批准一个 proposal：追加一条 `active`，`supersedes=[该 proposal]`。这个 proposal 原本要取代的条目也一并视为被取代。
  - 替换一条有效偏差：追加一条 `active` 取代它。
  - 拒绝一个 proposal：追加一条 `rejected`，`supersedes=[该 proposal]`。
- `effective`：生成 Markdown，把仍然有效的偏差按 rule_ref 分组，注明每条取代了谁，另列已被取代或拒绝的条目（标明被谁取代或拒绝）。原规则以 rule_ref 指向的原文为准。
- `pending`：列出 proposed 条目，顺序为 C、B、A（最需要用户的排在前面）。tier B 会显示距默认处理还剩多少小时，时限由 `--soft-timeout-h` 给出，代码里没有写死。不给这个参数时只提示无法计算。工具本身不执行任何默认处理。

退出码：0 正常，1 违规、发现篡改或拒绝追加，2 输入错误。

## 4. constraints_scan.py：prompt 头行与合规扫描

```bash
python3 constraints_scan.py header CONSTRAINTS.md
# → CONSTRAINTS sha256=<文件 sha256> version=<文件头 version: 字段>
python3 constraints_scan.py scan --constraints CONSTRAINTS.md returned/ draft.md [--exclude '*.png'] [--json]
# → path:line:pattern<TAB>原文摘录；有命中时退出码 1
```

- `header` 的输出放在发给 DeepSeek 或 Codex 的每条 prompt 的第一行。文件前 30 行里没有 `version:` 时退出码 2。
- `scan` 从 CONSTRAINTS.md 中 ```` ```forbidden ```` 代码块读取禁用正则：
  - 每行一个，`#` 开头的行是注释；
  - 默认不区分大小写，单个模式需要区分时写成 `(?-i:...)`；
  - 跳过二进制文件、`.git` 等目录，以及 CONSTRAINTS 文件本身。
- 通用示例见 `examples/CONSTRAINTS.example.md`，不含课题数据。
- 命中只说明需要人工复核。工具不会改动或删除被扫描的文件。

退出码：0 无命中，1 有命中，2 输入错误（没有 forbidden 块或正则写错）。

---

## 测试

```bash
cd opskit && python3 -m unittest discover -s tests
```

- `tests/fixtures/` 下的 ORCA 日志全部是**自己写的合成片段**，不含任何真实分子或数据。
- 夹具的扩展名用 `.log` 而不是 `.out`，因为仓库的 pre-commit guard 会拒绝提交 `*.out`。测试中需要 `.out` 的场景会在临时目录里现场生成。
- 覆盖的场景：
  - 先 CONVERGED、后出现小写 did not converge，判为未收敛（分属两个块、同一块内各测一次）；
  - ScanTS 式日志（中间某个扫描步未收敛，最后的 TS 优化收敛），判为收敛；
  - −5.2 cm⁻¹ 加阈值 10，单列为 soft_negative，hard 为 0；
  - −250 cm⁻¹ 判为 hard；
  - T 不符判为 fail；
  - spec 缺字段，退出码 2；
  - lane_status 的 done/failed/stale/overdue/heartbeat 递增，以及只读验证（扫描前后目录快照一致）；
  - deviations 的篡改检测、tier 规则和 effective 视图；
  - constraints 扫描命中与不命中。

## 目录

```
opskit/
  orca_qc.py  lane_status.py  deviations.py  constraints_scan.py
  examples/   CONSTRAINTS.example.md  qc_spec.example.json  expected_hours.example.json  lane_layout.example.json
  tests/      test_*.py  _util.py  fixtures/*.log（合成）
```
