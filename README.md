# ChemFlow

面向催化研究的计算化学工作流。用 JSON 登记研究协议、计算方法和判据，调度任务并回收可核验的产物。

## ChemFlow 2.0 dev4

- [安装与本地快速开始](v2/README.md)
- [研究协议与输入](v2/docs/research-packs.md) · [反应路径与溶液热化学](v2/docs/pathway-and-solvation.md)
- [ORCA 工具链](docs/orca-setup.md) · [私有云部署](v2/docs/cloud-setup.md) · [作业管理](v2/docs/batch-workflows.md)

## 第一代示例

在仓库根目录用 Python 3.12 运行。演示生成 ORCA 输入、动力学结果、SBML 模型及实验清单，使用示例参数和合成数据。

```bash
python -m pip install -r requirements.txt
python -m chemflow doctor
python -m chemflow demo --out runs/first
```

[钴催化示例](projects/co/README.md)与[铁催化示例](projects/fe/README.md)分别保留文献基准和输入。首批实验清单用 `python -m chemflow handoff co --out runs/co-handoff` 生成，输出为 `next_batch.csv`。运行铁示例时把 `co` 换成 `fe`，并使用独立的输出目录。

- [接入新课题](docs/reuse.md) · [量子化学](docs/quantum.md) · [数据与实验决策](docs/data.md)
- [回归测试与验证记录](docs/verification.md) · [CREST、xTB 与 RDKit 环境](environment.yml)

计算输出放在 `runs/`，私有研究资料放在 `private/`。
