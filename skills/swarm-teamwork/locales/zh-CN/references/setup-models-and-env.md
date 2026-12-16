# 启动指南：模型与环境（v1.1.0）

仅在 Block A 由 `coordinator` 或 `explorer` 阅读一次。先用工具核验事实，无法确认时写明 `"cannot be confirmed"`。

## 1. 模型选择（`coordinator`）

- 调用 `swarm{action:"models", all:true}` 并运行 `pm_track.py sync-models --models-json <json-or-file> --catalog <catalog-path>`；`model-catalog.json` 记录本地有效完成成本与评审逃逸次数。
- 按任务范围与评审风险匹配推理档位（`low`、`medium`、`high`，或在多次失败后使用 `xhigh`）。
- 整理价格、上下文窗口、视觉支持、实时配额与能力来源，留待 Checkpoint 1 一并确认模型与推理档位。

## 2. 环境探测（Block A `explorer`）

- 运行 `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py env-probe --repo-dir <dir> --out <artifact_dir>/tmp/env-summary.md`（仅在需要安装包时追加 `--check-pypi`）。
- 严禁修改仓库、安装包或变更进度状态；完成后向 `@coordinator` 发送 `[done]` 并调用 `swarm_wait`。
