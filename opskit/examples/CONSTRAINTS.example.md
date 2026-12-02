---
version: 0.1-example
---
# 项目硬约束（通用示例，不含任何课题数据）

> 这是 `opskit/constraints_scan.py` 的格式示例。把它复制到**私有**仓库，
> 按项目改写各节内容并递增 `version:`。每条发给外部 agent 的 prompt 第一行写
> `python3 constraints_scan.py header CONSTRAINTS.md` 的输出。

## 1. 红线（违反即作废，不得以任何理由降级）

- 本项目是纯计算研究：不设计、不建议任何实验室操作或采购。
- 不修改服务器系统配置、环境变量注入、云账号权限。
- 不删除运行目录中的任何文件；不强制推送。
- 预算或资源上限只能由用户提高。

## 2. 不可降级项（执行方遇阻时只能停下报告，不能自行替换）

- 理论方法、基组、溶剂模型：<填写冻结方案中的值与出处>
- 收敛标准、虚频判据：<填写冻结方案中的值与出处>
- 计算程序及版本：<填写>

## 3. 可放宽项（只限资源与调度）

- 并行核数、内存分配、作业顺序、节点选择，在不改变计算内容的前提下可调整，
  调整须先写偏差登记（tier A）。

## 4. 角色边界

- 执行 agent：只执行已批准的步骤；遇阻停下报告。
- 审查 agent：只读证据文件，不直接改运行目录。
- 用户：唯一能批准科学类（tier C）偏差的人。

## 5. 禁用模式（constraints_scan.py scan 读取本节代码块）

每行一个 Python 正则，默认不区分大小写；`#` 开头为注释。

```forbidden
# 实验室相关（纯计算项目不应出现）
wet[ -]?lab
glove ?box
qNMR
bench[ -]?top (synthesis|experiment)
# 环境与权限的越界修改
DYLD_LIBRARY_PATH
gcloud\s+(projects\s+add-)?iam
# 破坏性命令
\brm\s+-[a-zA-Z]*r[a-zA-Z]*f
git\s+push\s+.*--force
--force\b
```
