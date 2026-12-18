# opskit：只读运维小工具集

这趟实验里，每个阶段都在重新写一遍“只读运维工具”：逐作业 QC、作业状态扫描、偏差登记、外部 agent 产物的合规检查。opskit 把这些工具沉淀成**通用、不含课题数据**的组件。

- 只用 Python 3.9+ 标准库，不依赖 ChemFlow，也不需要安装。整个目录可以直接拷到 macOS 自带的 `python3` 或 Linux 服务器上运行。
- 课题相关的内容（阈值 spec、CONSTRAINTS、偏差登记、期望时长）都放在**私有**仓库。本目录只有工具、合成测试夹具和通用示例。

## 设计原则

1. **只读**。工具不写作业目录，不改标志文件，不发信号，不杀进程。唯一的输出是调用者指定的文件（stdout、`--out`、登记文件）。`orca_qc` 的 `--out` 落在日志所在的作业目录里、`lane_status` 的 `--out` 落在 JOBS_ROOT 里时，工具拒绝执行（退出码 2）。注意 `orca_qc` 只认得作业目录本身，写到 `JOBS_ROOT/<job>/qc.json` 这类位置它不会拦，输出位置由调用方负责放到运行目录之外。按 R4 §4.1，这属于 **Class 1 只读观察**：K4 运行期间可以上线，回滚只需停掉 cron。
2. **不阻塞**。`verdict`、`state`、`overdue` 都只是报告，不推进也不阻塞任何流程。推进与否仍按冻结方案和常设授权来定。
3. **科学阈值和科学处理规则不设默认值**（K-01）。虚频阈值、软负频处理策略、T1 上限、温度容差、目标版本这些一律来自外部 spec 文件。缺少必需字段时退出码为 2；缺少需要核对的观测值、或出现 spec 没有声明如何处理的情况（例如有硬虚频但没声明期望个数）时，结论为 `indeterminate`，不会是 pass。spec 里要写 `source_ref`（比如 `<frozen-plan> §4.1(3)`），qc.json 会记下 spec 的 sha256。
4. **可追溯**。qc.json 里有工具自身、spec 和日志三者的 sha256。偏差登记用累积 sha256 链发现误改和截断（不能防恶意重算，见第 3 节）。constraints 头行带 sha256 和 version。
5. 运维参数（stale 小时数、overdue 倍数、目录布局）不属于科学判据，可以有默认值，也都能改。

| 工具 | 用途 | 对应经验条目 | R4 最小集合 |
|---|---|---|---|
| `orca_qc.py` | 只读逐作业 QC（ORCA 6.x） | A-06、A-07、A-08、A-10、K-01、K-07 | M3 |
| `lane_status.py` | 只读 task 级作业状态扫描，写 status.json 和心跳 | H-10、H-11 | M2 |
| `deviations.py` | 偏差（DR）append-only 登记，以及“当前有效偏差”视图 | B-04、B-05 | M5 |
| `constraints_scan.py` | 给 prompt 加 CONSTRAINTS 头行，并扫描外部 agent 产物里的禁用模式 | H-03（J-01） | M1 |
| `supervisor/` | 长时间计算的 30 分钟监督链：提示词、每轮流程、服务器守护脚本、镜像循环、部署/停作业模板（见 `supervisor/README.md`） | H-10、H-11、B-04 | M2、M5 |

---

## 1. orca_qc.py：只读逐作业 QC

```bash
python3 orca_qc.py JOBDIR --spec qc_spec.json [--out qc.json] [--expect-imag 0|1] [--expect-T 323.15] [--segment N]
python3 orca_qc.py --log path/to/job.out --spec qc_spec.json --expect-imag 1
```

JOBDIR 模式只在目录第一层找 `*.out` 和 `*.log`，只接受带 ORCA 横幅的文件。恰好一个时使用它；一个都没有（比如只有 slurm 日志）或多于一个时退出码 2，请改用 `--log` 指定，工具不去猜。

**spec（JSON）**，示例见 `examples/qc_spec.example.json`，其中的数值只是格式示例：

| 字段 | 必需 | 含义 |
|---|---|---|
| `spec_id` | 是 | spec 标识 |
| `source_ref` | 是 | 阈值出处，例如 `<frozen-plan> §4.1(3)` |
| `imag_threshold_cm1` | 是 | 正数。ν ≤ −阈值记为 `hard_imaginary`；−阈值 < ν < 0 记为 `soft_negative`，单列 |
| `temperature_tol_K` | 是 | 温度核对容差 |
| `soft_negative_policy` | 是 | `warn` / `indeterminate` / `fail`，**没有默认值**。存在软负频时该项检查取这个状态，决定 verdict。U11 未决期间用 `indeterminate`：含软负频的物种 verdict 为 indeterminate（退出码 3），不会被当作干净结果送进下游 |
| `expected_imag_count` | 否 | 期望的硬虚频个数（极小点 0，TS 1）。也可以用 `--expect-imag`；两者都给且不一致时退出码 2 |
| `unstable_wavefunction_policy` | 否 | `warn` / `indeterminate` / `fail`。评估段内**出现过任何一次** unstable，或稳定性分析无法识别时的处理；不给时按 `indeterminate`（保守判定，不是科学阈值） |
| `s2_max_deviation` | 否 | 给了才判：\|⟨S²⟩ − S(S+1)\| 的上限；S 取 spec 的 `multiplicity`，没有则取日志里的多重度 |
| `multiplicity` | 否 | 给了才判：日志多重度必须等于它 |
| `t1_max` | 否 | T1 上限 |
| `expected_engine_version` | 否 | 例如 `6.1`，可以匹配 `6.1` 和 `6.1.x` |
| `temperature_K` | 否 | 计划温度。也可以用 `--expect-T` 给出；两者都给且不一致时退出码 2 |
| `pressure_atm` | 否 | 计划压力。比较精度取 ORCA 打印位数的半个单位，这是格式精度，不是科学容差 |

**解析内容**（只读，流式读取）包括：程序版本；`ORCA TERMINATED NORMALLY` 与错误终止（`error termination`、`aborting`）；优化收敛（规则见下）；最后一个 `FINAL SINGLE POINT ENERGY`；最后一个 `VIBRATIONAL FREQUENCIES` 块（含缩放因子），按 spec 分类为 hard/soft/零/正；最后一个热化学块里的 Temperature、Pressure、G-E(el) 和 Final Gibbs free energy；T1 diagnostic；⟨S²⟩ 与多重度；稳定性分析结论（优先匹配 `Stability Analysis indicates a(n) STABLE/UNSTABLE`，"not stable" 判为 unstable，识别不了记为 unrecognized）；是否出现 `IRC PATH SUMMARY`；DLPNO 分量 E(0)、E(CORR)(corrected)、Triples Correction (T)、E(CCSD(T))。输入回显行（`|  12> ...`）不参与解析。

**稳定性**：评估段内的每一条稳定性结论都记进 `observations.stability_events`（行号、结论、原文），`stability_any_unstable` 表示是否出现过 UNSTABLE。用 `StabRestartUHFifUnstable true` 时，ORCA 发现 RKS 不稳定后会以 UKS 重算并再分析一次，最后一条通常是 stable；本工具**不让最后的 stable 掩盖之前的 unstable**：只要出现过一次，就按 `unstable_wavefunction_policy` 判定，`stability.first_conclusion` / `last_conclusion` 也一并给出。需要据“RKS 不稳定”触发换 UKS 之类规则的流程，应读 `stability_any_unstable`，而不是看 verdict。

**合成夹具标记**：以 `# SYNTHETIC-ORCA-FIXTURE` 开头的行被解析器忽略（真实 ORCA 输出不会以它开头），并在 `observations.synthetic_fixture` 记 true、加一条 warn。仓库里所有合成夹具第一行都是 `# SYNTHETIC-ORCA-FIXTURE (not real ORCA output)`；pre-commit guard 只对带这个标记的文件豁免 ORCA 签名检查，真实日志不得放进夹具目录。

**多作业分段**：一个输出里可能有多个作业（`$new_job`）或被追加的重跑。工具在以下标记处切段：`$$$$ JOB NUMBER n $$$$` 行、单独一行的 `$new_job`、第二个及以后的 ORCA 横幅（追加的重跑）。还没有任何内容的段遇到标记时只改标签，不新开段。
- 默认取最后一段的数值（`--segment N` 可指定），能量、频率、热化学、T1、DLPNO 分量全部取自同一段；遇到新的 `E(0)` 时整组 DLPNO 分量和 T1 清空重来，不会把前一组的 (T) 配到后一组上。
- **较早段的问题不会被最后一段掩盖**（默认模式）：任何较早段的优化未收敛（有优化块却没有收敛语句，或出现优化未收敛语句）→ `other_segments_optimization` fail；任何较早段的最后一个频率块里有硬虚频 → 一条 warn 写明段号和个数，外加 `other_segments_imaginary_verdict` indeterminate（期望个数只作用于被评估的段，较早段要单独用 `--segment N --expect-imag K` 评估）。例如 `! Opt Freq` 未收敛、再接 `$new_job` 单点，结果是 fail 而不是 pass。
- 给了 `--segment N` 时只评估该段，其他段的优化未收敛和硬虚频列在 `other_segments` warn 里，不影响 verdict。
- 终止检查看整个文件：任何一段出现错误终止，或最后一段缺 `ORCA TERMINATED NORMALLY`，都判 fail。
- 检测到多段时加一条 `multi_segment` warn；`observations.segments` 列出每段的摘要。
- 输入回显里声明了 k 个 `$new_job`、却只识别出不到 k+1 段时，记 `segmentation` indeterminate：说明分段标记没认出来，不能确定数值属于哪个作业。
- 这些标记是按对 ORCA 6 输出的了解写的，尚未用真实的多作业日志核对；compound 作业的分段标记没有处理。

**收敛规则**（A-08）：
- 遇到 `GEOMETRY OPTIMIZATION CYCLE 1` 就开始一个新块，状态重置。
- `THE OPTIMIZATION HAS CONVERGED` 记为收敛；不区分大小写的 `did not converge` 或 `has not converged` 记为未收敛。
- 结论取最后一个事件。
- 报告优化块个数和最后一块的循环数。
- 最后一块里没有任何收敛语句时，判为 fail。
- 含 `IRC` 的 “did not converge” 行算作 IRC 未收敛（单独一条 warn），不算优化事件。
- 最后收敛、但之前有块未收敛（比如扫描步）时加一条 warn。

**checks 与 verdict**：每项检查的 status 取 `pass|fail|warn|indeterminate|n/a` 之一，`required` 标明该项是否必须能核对。
- verdict = `fail`：任何一项 fail。
- verdict = `indeterminate`：没有 fail，但有一项是 indeterminate，或有 required 的检查是 n/a。例如：软负频且 `soft_negative_policy=indeterminate`；有硬虚频却没有声明期望个数；稳定性 unstable 且策略为 indeterminate；给了 `--expect-imag` 却没有频率块；命令行给了 `--expect-T` 却没有热化学块；日志在读取期间被改写。
- 其余情况为 `pass`。`warn` 不影响 pass。
- 没有硬虚频、也没有声明期望个数时，`imaginary_modes` 记 n/a 并写明“未声明期望”。

退出码：0 pass，1 fail，2 输入或 spec 错误，3 indeterminate。

## 2. lane_status.py：只读 task 级状态扫描

```bash
python3 lane_status.py --root /data/jobs --node node-a \
    --state-file /data/opsstatus/status.json --out /data/opsstatus/status.json \
    [--expect expected_hours.json] [--stale-hours 6] [--overdue-factor 1.6] \
    [--layout lane_layout.json] [--scratch /scratch]
```

**默认布局**与现有 lane 一致，可以用 `--layout` 覆盖，见 `examples/lane_layout.example.json`：
- 步骤目录为 `JOBS_ROOT/<job>/<NN_step>/`，里面的标志文件有 `START`、`END`、`DONE`、`FAILED`、`WAITING`；
- 作业完成时写 `<job>/JOB_DONE`；
- 每个步骤取最新的 `*.out`，读末尾 4 KB。

**重试语义**：START 的 mtime 晚于某个 FAILED/DONE/END 时，这个旧标志视为上一轮尝试的残留，不参与判定，按新一轮尝试判 running 或 stale，hint 里注明“old flag(s) overridden”。同理，mtime 早于 START 的 .out 是上一轮的日志，不用它的末尾判定（hint 注明“log predates START”）。node-a 的 run_job 重试时会不会清理旧标志，**尚未向 DeepSeek 核实**；即使它会清理，这条规则也不会误判。

**不可读的目录**：某个作业或步骤目录不可读（权限、扫描中途被归档或删除）时，该项记 `state: "unreadable"`（作业级的 `step` 为 null），带上 `error` 并写进 `warnings`，其余目录照常扫描。只有 JOBS_ROOT 本身不可读时才退出码 2。

**状态判定**，按优先级从高到低（已先剔除比 START 旧的终态标志）：

| state | 条件 |
|---|---|
| failed | 有 `FAILED`，或者 .out 末尾含 `aborting` / `error termination` 且没有 `ORCA TERMINATED NORMALLY` |
| done | 有 `DONE`；或者有 `END` 且 .out 正常结束（hint 会注明“END without DONE flag”） |
| unknown | 有 `END`，但没有 DONE/FAILED，也没有正常结束，需要人工看 |
| stale | 有 START 无 END，且最新 .out 超过 `--stale-hours` 小时没有更新（没有 .out 时看 START 的时间） |
| running | 有 START 无 END，且未超时 |
| waiting | 只有 `WAITING`。旧 run_job 留下的 WAITING 没有意义，所以一旦有 START 就忽略 WAITING |
| queued | 没有任何标志文件 |
| unreadable | 目录或其中的文件无法读取 |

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
- `counts.failed > 0`、`stale > 0`、`unknown > 0` 或 `unreadable > 0`；
- 有步骤 `overdue = true`；
- `changes_since_prev` 里出现 `to: failed`。

### 在服务器上用 cron 每 5 分钟运行

cron 本身不挂在终端上，所以不需要 nohup。但一定要把输出重定向，并用 `flock -n` 防止上一轮还没跑完时下一轮又启动。

```cron
# m h dom mon dow  command        （服务器本地时区无所谓：*/5 与时区无关，status.json 内一律 UTC）
*/5 * * * * /usr/bin/flock -n /tmp/lane_status.lock /usr/bin/python3 /opt/opskit/lane_status.py --root /data/jobs --node node-a --state-file /data/opsstatus/status.json --out /data/opsstatus/status.json --expect /data/opsstatus/expected_hours.json >>/data/opsstatus/lane_status.cron.log 2>&1 </dev/null
```

- 安装前先备份现有 crontab：`crontab -l > ~/crontab.bak.$(date -u +%Y%m%dT%H%MZ)`，再用 `crontab -e` 追加上面这一行。不要用 `crontab file` 整体覆盖。
- 通过 ssh 远程手动跑一次时，后台命令要整体写成 nohup 形式，否则 ssh 会挂住：
  `ssh node-a 'nohup /usr/bin/python3 /opt/opskit/lane_status.py ... >/dev/null 2>&1 </dev/null &'`
- status 目录必须放在 JOBS_ROOT 之外，工具会拒绝写进 JOBS_ROOT。
- 上线流程（R4 §4.3，Class 1）：先与人工检查并行影子运行 24 h，逐条对照一致后再作为主监控。回滚只需注释掉这一行 cron，不留任何残留。

## 3. deviations.py：偏差 append-only 登记

登记文件为 JSON Lines（一行一条，不依赖 YAML），字段顺序固定：

```json
{"id": "DR-S2-0007", "ts_utc": "2026-12-02T03:04:05Z", "stage": "S2", "tier": "B",
 "rule_ref": "<frozen-plan> §4.1(3)", "change": "...", "quantified_impact": "...",
 "science_changed": false, "decided_by": "claude", "status": "proposed", "supersedes": []}
```

可选字段（有值时存在必需字段之后，并在 effective 视图中显示）：`direction`（影响方向，自由文本）、`first_result_seen_at`（首次看到受影响结果的 UTC 时间，`YYYY-MM-DDTHH:MM:SSZ`，用来区分“看结果之前/之后”定的偏差）、`legacy_id`（保留历史编号，如 `D<frozen-plan>`，不得重复）、`source_ref`（决定记录在哪里）。命令行对应 `--direction`、`--first-result-seen-at`、`--legacy-id`、`--source-ref`。`add --json` 只接受上述必需字段（除自动生成的 `id`、`ts_utc`）和这四个可选字段；出现任何其他字段（例如 `orig_ts`、`source`）都会以退出码 2 拒绝，并列出支持的字段名，不会静默丢弃。

```bash
# 追加：id（DR-<stage>-NNNN，按 stage 递增）和 ts_utc 自动生成；status 默认 proposed
python3 deviations.py add --file ops/deviations.jsonl --stage S2 --tier A \
    --rule-ref "RUNBOOK §2" --change "并行核数 16→12" --impact "墙钟约 +25%，不改计算内容" \
    --science-changed false --decided-by claude --status active
python3 deviations.py add --file ops/deviations.jsonl --json @entry.json

python3 deviations.py validate  --file ops/deviations.jsonl [--expect-head <链头前缀>] [--min-entries N]
python3 deviations.py effective --file ops/deviations.jsonl --stage S2 [--out effective_S2.md]
python3 deviations.py pending   --file ops/deviations.jsonl --soft-timeout-h 12 [--json]
```

- **只追加**：`add` 加锁（flock）后先校验整个登记文件，有问题就拒绝追加；登记文件非空但 `.chain` 缺失时也拒绝。通过后追加一行，fsync，再回读，确认最后一行和链头都一致，然后在 stderr 打印链头并**提示立即把登记文件和 .chain 提交、推送到 git 远端**。
- **哈希链的能力边界**：同目录有一个 `.<stem>.chain` 文件（对应 `deviations.jsonl` 就是 `.deviations.chain`），每行存一个累积 sha256：`h_i = sha256(h_{i-1} + "\n" + line_i)`。`validate` 重算整条链，能发现**误改**历史行、只删登记文件的行、或绕过本工具手工追加。它**不能**防恶意改写：链没有密钥，改完内容再重算 .chain 就能通过；登记文件和 .chain 同时截掉末尾几行，单靠本地文件也发现不了（在 .chain 里记条目数同样可以被一起改掉，所以没有做）。
- **真正的锚是 git 远端**：每次 add 后提交并推送，远端历史才是不可悄悄改写的记录。需要在本地核对时，用 `validate --expect-head <提交信息或汇报里记下的链头>`（锚定的链头必须仍在重算出的链中，之后追加的条目不影响）和 `--min-entries N`（条目数不得少于已知值），两者都能发现“同步截断”和“改完重算”。
- **单写者**：flock 只在单机有效。Mac 和服务器上的两个 clone 同时 add 再合并，会产生重复 id 和链冲突，所以登记文件只能由一个写者追加。私有仓库里建议给 `*.jsonl` 和 `.*.chain` 设 `.gitattributes` 的 `-text`，防止换行转换破坏链。
- **validate 规则**：
  - id 唯一，格式为 `DR-<stage>-NNNN`，且与 stage 一致；
  - ts_utc 单调不减；
  - supersedes 只能引用更早的条目；
  - `science_changed=true` 只能是 tier C，因此生效时必须 `decided_by=user`；
  - tier C 在 status ≠ proposed 时必须 `decided_by=user`；
  - **取代 tier C 的条目**：沿 supersedes 做传递闭包（提案 → 提案要取代的条目 → ……），只要闭包里有 tier C，该条目生效（`active`，包括批准提案）就必须 `decided_by=user`，无论它自己是哪一档；这样“先提案、再由 Claude 批准”的两步走、以及经由中间条目的级联撤销都绕不过用户；
  - 提案本身的闭包里有 tier C 时，提案必须是 tier C；
  - 批准一个提案的条目不能降档：tier 不得低于提案，提案 `science_changed=true` 时批准条目也必须为 true；
  - 拒绝 tier C 条目的条目必须 `decided_by=user`；`rejected` 只能针对 proposed 条目；
  - `legacy_id` 不得重复。
- **在只追加的前提下怎样记录决定**：
  - 批准一个 proposal：追加一条 `active`，`supersedes=[该 proposal]`。这个 proposal 原本要取代的条目也一并视为被取代。
  - 替换一条有效偏差：追加一条 `active` 取代它。
  - 拒绝一个 proposal：追加一条 `rejected`，`supersedes=[该 proposal]`。
- `effective`：生成 Markdown，把仍然有效的偏差按 rule_ref 分组，注明每条取代了谁，另列已被取代或拒绝的条目（标明被谁取代或拒绝）。原规则以 rule_ref 指向的原文为准。
- `pending`：列出 proposed 条目，顺序为 C、B、A（最需要用户的排在前面）。只有 **tier B 且 `science_changed=false`** 的条目会显示距默认处理还剩多少小时、超时后提示“可按默认处理”；时限由 `--soft-timeout-h` 给出，代码里没有写死，不给时只提示无法计算。科学改动永远显示“须用户决定”。工具本身不执行任何默认处理。

退出码：0 正常，1 违规、发现篡改或拒绝追加，2 输入错误。

## 4. constraints_scan.py：prompt 头行与合规扫描

```bash
python3 constraints_scan.py header CONSTRAINTS.md
# → CONSTRAINTS sha256=<文件 sha256> version=<文件头 version: 字段>
python3 constraints_scan.py scan --constraints CONSTRAINTS.md returned/ draft.md [--exclude '*.png'] [--json] [--allow-skip]
# → path:line:pattern<TAB>原文摘录；有命中时退出码 1；有文件没扫到时退出码 4
```

- `header` 的输出放在发给 DeepSeek 或 Codex 的每条 prompt 的第一行。文件前 30 行里没有 `version:` 时退出码 2。
- `scan` 从 CONSTRAINTS.md 中 ```` ```forbidden ```` 代码块读取禁用正则：
  - 每行一个，`#` 开头的行是注释；
  - 默认不区分大小写，单个模式需要区分时写成 `(?-i:...)`；
  - 不进入 `.git` 等目录，跳过 CONSTRAINTS 文件本身；
  - 带 BOM 的 UTF-8/UTF-16/UTF-32 会按 BOM 解码后扫描；
  - **扫不了的文件**（二进制，如 .docx/.pdf；非 UTF-8 且无 BOM；符号链接；FIFO 等特殊文件；超过 `--max-bytes`；无法读取）逐个列在 stderr（JSON 输出的 `skipped`）里并计数。存在这类文件时退出码为 4，避免“没扫到也报干净”；确认无妨时加 `--allow-skip`（仍会列出）。.docx/.pdf 请先转成文本再扫。
- 通用示例见 `examples/CONSTRAINTS.example.md`，不含课题数据。
- 命中只说明需要人工复核。工具不会改动或删除被扫描的文件。

退出码：0 无命中且全部扫到，1 有命中（优先于 4），4 无命中但有文件没扫到（除非 `--allow-skip`），2 输入错误（没有 forbidden 块或正则写错）。

---

## 测试

```bash
cd opskit && python3 -m unittest discover -s tests
```

- `tests/fixtures/` 下的 ORCA 日志全部是**自己写的合成片段**，不含任何真实分子或数据。
- 夹具的扩展名用 `.log` 而不是 `.out`，因为仓库的 pre-commit guard 会拒绝提交 `*.out`。测试中需要 `.out` 的场景会在临时目录里现场生成。每个夹具第一行是 `# SYNTHETIC-ORCA-FIXTURE (not real ORCA output)`，有测试检查这一点。
- 覆盖的场景：
  - 先 CONVERGED、后出现小写 did not converge，判为未收敛（分属两个块、同一块内各测一次）；
  - ScanTS 式日志（中间某个扫描步未收敛，最后的 TS 优化收敛），判为收敛；
  - −5.2 cm⁻¹ 加阈值 10，单列为 soft_negative，hard 为 0；`soft_negative_policy` 三种取值分别给出 pass/indeterminate/fail；
  - 有硬虚频但没声明期望个数判为 indeterminate；`expected_imag_count` 与 `--expect-imag` 冲突时退出码 2；
  - 两作业输出只取最后一段（前一段的 (T)、T1 不会串过来）；追加的重跑出现错误终止判 fail；回显声明了多作业却认不出分段时判 indeterminate；IRC 的 “did not converge” 不算优化事件；
  - 不稳定波函数（含 “not stable” 措辞）按 `unstable_wavefunction_policy` 处理；先 UNSTABLE 后 stable（重启 UHF）不被掩盖；⟨S²⟩ 偏差和多重度给了才判；
  - 较早段优化未收敛 → fail，较早段硬虚频 → indeterminate，`--segment N` 时其他段问题只列 warn；合成标记行被忽略；
  - −250 cm⁻¹ 判为 hard；
  - T 不符判为 fail；
  - spec 缺字段，退出码 2；
  - lane_status 的 done/failed/stale/overdue/heartbeat 递增、只读验证（扫描前后目录快照一致）、重试覆盖旧标志、不可读目录记 unreadable 而不崩溃；
  - deviations 的 `--json` 未知字段被拒、篡改检测、tier 规则（含“提案 + 批准”绕过 tier C 和级联撤销）、science_changed 只能是 tier C、批准不降档、可选字段、外部锚点（`--expect-head` / `--min-entries` 发现同步截断）、effective 视图；
  - constraints 扫描命中与不命中、UTF-16 BOM、跳过文件时退出码 4、符号链接和 FIFO 不卡死。

## 目录

```
opskit/
  orca_qc.py  lane_status.py  deviations.py  constraints_scan.py
  examples/   CONSTRAINTS.example.md  qc_spec.example.json  expected_hours.example.json  lane_layout.example.json
  tests/      test_*.py  _util.py  fixtures/*.log（合成）
```
