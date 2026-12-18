# supervisor：长时间计算的 30 分钟监督链

在两台共享服务器上连续跑几周量子化学作业时，我们用的一套监督机制，分四层。前两层是给 AI 监督者的提示词和流程，后两层是一直在运行、不依赖监督者在线的脚本。

```
定时触发（每 32 分钟一次的短消息）
  └─ 监督者（Claude）：读要点文件 + 运行日志 → 判定 → 写脚本 → 写记录 → 汇报
        └─ 执行 agent（DeepSeek harness 等）：只运行给定的命令，原样返回输出
              └─ 服务器：watchdog + 两个闸门 + lane 调度器 + run_job（7×24 小时）
本地电脑：镜像循环（每 5 分钟把完成的 step 拷回来，推送到私有结果仓库）
每小时兜底检查（独立定时任务）：发现服务器异常或监督链中断
```

本目录只有通用的工具、模板和提示词，不含任何课题数据。主机名、密钥路径、判据阈值和作业名都放在私有仓库，用 `config.example.env` 里的环境变量传进来。

## 目录

| 路径 | 内容 |
|---|---|
| `prompts/01_trigger.md` | 续链触发提示词、停止与重启 |
| `prompts/02_standing_prompt.md` | 常驻提示词：底线、授权、记录、汇报格式 |
| `prompts/03_round_procedure.md` | 每轮第 0–8 步、内存三级、判据、部署与停作业、热化学口径 |
| `prompts/04_readonly_check.md` | 给执行 agent 的固定前缀和只读检查命令 |
| `prompts/05_hourly_fallback.md` | 每小时兜底检查的提示词 |
| `server/watchdog.sh` | 磁盘保护（SIGSTOP/SIGCONT）、HOLD_NEW、HEALTH.json、闸门自愈 |
| `server/mem_gate.sh`、`server/io_pressure_gate.sh` | 内存闸门、I/O 压力闸门 |
| `server/run_job.sh` | 依次运行一个作业的 step，写 START/END/DONE/FAILED |
| `server/lane_scheduler.sh` | 按 rank 门控、带优先级让位的 lane 调度器（主机级 flock） |
| `server/res_sampler.sh` | 每 30 秒采样每个 step 的进程数、RSS/PSS、模块、优化循环数 |
| `server/health_report.sh` | 一次性只读健康报告 |
| `server/start_guards.sh` | 启动或确认守护进程，可重复执行 |
| `local/mirror_loop.sh` | 本地镜像加推送循环（只推私有仓库，带泄漏检查） |
| `templates/deploy_batch.sh` | 部署一批作业：CLEAR 检查 → tar → 两侧 sha256 比对 → 启动 lane |
| `templates/stop_step.sh` | 按 DR 停一个 step：只发 SIGTERM，保留证据 |

## 服务器端布局

```
$CF_ROOT/
  watchdog.sh mem_gate.sh io_pressure_gate.sh run_job.sh lane_scheduler.sh res_sampler.sh
  HOLD_NEW            0/1，只有 watchdog 写
  HEALTH.json         每 60 秒更新
  watchdog.log  <lane>.list  <lane>.log
  jobs/<job>/<NN_step>/<name>.inp   START END DONE|FAILED  RES.tsv  [NEEDS] [WAITING]
```

所有守护脚本都遵守三条：只动本账号、且 cwd 在 `$CF_ROOT/jobs` 下的进程；不杀进程；不删文件。

## 快速开始

1. 服务器上：把 `server/*.sh` 拷到 `$CF_ROOT`，先 `DRY=1 bash watchdog.sh` 看一轮 HEALTH，再 `bash start_guards.sh`。
2. 本地电脑上：填好 `config.env`，在自己的终端里先 `bash local/mirror_loop.sh --once --nopush`，正常后再后台运行。
3. 在私有仓库写要点文件（流程、底线、判据、授权）和空的运行日志。
4. 把 `prompts/01_trigger.md` 那段短消息发给监督者，链条开始。

## 设计里的几条经验

- **触发消息要短**。细节写进文件，消息只指向文件。消息越写越长，终会在某一轮被截断，链条就断了。
- **执行 agent 只做执行**。固定前缀禁止它重试、加测试、套 timeout、解读结果；判定一律对照镜像原件。
- **健康优先于进度**。内存分三级，解除要连续两轮达标；SIGSTOP 不释放内存，不能当内存处置手段。
- **频率取最后一个块**。OptTS+Freq 输出里还有初始 Hessian 块。
- **部署前先过 sha256**。部署脚本的 sha256 由监督者记录、执行 agent 核对；输入在两侧比对后才启动。
- **停作业要有授权和 DR**。只发 SIGTERM，保留 run_job.sh 让它自己写 END/FAILED，留下 STOPPED 文件。
- **独立的每小时兜底**。定时消息可能延迟送达（遇到过延迟两天），兜底任务能发现链条断了。
- **结果只进私有仓库**。镜像循环推送前做泄漏检查；本公开仓库的 `tools/precommit_guard.sh` 是第二道防线。

这套机制和 opskit 的其他工具配合使用：`orca_qc.py` 做逐作业 QC，`lane_status.py` 做状态扫描，`deviations.py` 登记 DR，`constraints_scan.py` 给执行 agent 的提示词加 CONSTRAINTS 头行。
