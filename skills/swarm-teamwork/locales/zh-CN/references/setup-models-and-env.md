# 模型与环境探测指南（v2.1.3）

适用于 Block A 阶段的 `coordinator` 与 `explorer`。凡属事实均须先通过工具核实，无法证实则明确写 `"cannot be confirmed"`。

## 1. 模型选择（主控 `coordinator`）

- 调用 `swarm{action:"models", all:true}` 并通过 `pm_track.py probe --models-json <json|file> --sync-models` 同步实时模型 ID（按需附加 `--fetch-openrouter` 或 `--fetch-litellm`，记录为二级外部元数据）。
- `model-catalog.json`（`schema_version` 5）跨项目累计每个模型的单位完成任务有效 token 成本与评审漏检逃逸次数。
- 按任务范围与风险匹配推理档位（`low`、`medium`、`high`，连续返工时升级 `xhigh`），并在 Checkpoint 1 一并向用户确认。

## 2. 环境探测（只读 `explorer`）

- 执行 `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py probe --repo-dir <dir> --locale <en|zh-CN> -o <artifact_dir>/tmp/env-summary.md`（仅 Git 仓库附加 `--vcs git`；`--vcs none` 与 `--vcs fs` 绝不调用 `git`；仅需装包时附加 `--check-pypi`）。
- 严禁修改仓库文件、安装依赖、改动调度状态或自行调用 `swarm{action:"model"}`。
- 向 `@coordinator` 发送简短 `[done]` 回执（含输出路径与退出码），随后执行 `swarm_wait`。
