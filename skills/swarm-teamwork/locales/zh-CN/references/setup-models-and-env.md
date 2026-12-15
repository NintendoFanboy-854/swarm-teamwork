# 启动指南：模型与环境 (v0.9.0)

在 Block A 中作为 `coordinator` 或 Block A `explorer` 仅读取一次（绝不传递给负责人、实现者或验证者）。通过 `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <cmd>` 调用跟踪器命令（使用 `--no-schedule`、`verify-hooks` 和 `sync-models` 时省略 `-f`）。在依赖记忆之前，先用工具或文件验证模型、仓库和环境事实；引用具体来源（官方模型卡片、实时目录输出、文件路径或带退出码的命令日志），使程度词与观察到的证据匹配，未验证时写明 `"cannot be confirmed"` 并指出缺失的证据，且使用平实对等的技术用语，不使用任何感叹号。

## 1. Schema 检查（`schema_version` 3）与 Hook 验证（仅限 Coordinator）

1. 对 `~/.gemini/config/swarm-teamwork/model-catalog.json`（Windows：`%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`）运行 `check-schema --no-schedule --catalog <catalog-path>`。恢复项目时省略 `--no-schedule`，并添加 `-f <artifact_dir>/schedule.json --artifact-dir <artifact_dir>`。`0.9.0` 版本已移除对 `schema_version` 1 和 2 的兼容；若退出码为 `1`，请保留已确认的事实，将其干净地重写为 `schema_version` 3，并重新运行直至退出码为 `0`。
2. 运行 `verify-hooks --use-cache`。该命令用于确认运行时规则允许空闲会话、拒绝超出范围的 worker 写入、拒绝 worker 写入 `REQUEST.md`、在 `schedule.json` 存在后（`init` 之后或恢复现有项目时）拒绝未注册的 worker 生成，并保持 hook 错误日志为空。在新项目中，可选的 Block A `explorer` 和 `critic` worker 在 `init` 创建 `schedule.json` 之前运行，且必须在检查点 1（Checkpoint 1）之前终止；在恢复现有项目（`schedule.json` 已存在）或 `init` 之后的任何时候，必须先通过 `add-worker` 注册每个 worker（包括 `explorer` 或 `critic`），再调用 `swarm{action:"add"}`，并在终止它们时记录 `kill-worker`。通过检查的结果会缓存 24 小时，除非插件文件、Python 路径或错误日志发生变化。

## 2. 实时模型同步与供应商冷却（仅限 Coordinator）

切勿硬编码模型 ID，也不要依赖记忆获取实时 API 或模型规格。在 `coordinator` 中调用 `swarm{action:"models", all:true}`，然后运行 `sync-models --models-json <json-or-file> --catalog <catalog-path>`。

`sync-models` 会从 OpenRouter（回退至 LiteLLM）获取定价、上下文窗口和 `supports_vision` 写入 `model-catalog.json`（`schema_version: 3`），同时保留 `user_confirmed` 条目以及 30 天内更新过的条目。通过 `swarm{action:"models", all:true}` 检查实时配额（恢复项目时还需检查 `schedule.json` 中的 `vendor_cooldowns`）。一旦 `schedule.json` 存在（`init` 之后或恢复项目时），当配额降至 `<= 5%`（默认 `--min-pct 5.0` 收尾预留）时运行 `check-quota --models-json <json-or-file> --catalog <catalog-path>`（或在遇到 HTTP 429 时运行 `vendor-cooldown --vendor <name> --until <duration-or-iso>`）。

使用 `supports_vision`、`source_tier`（`1` 官方模型卡片、`2` OpenRouter/LiteLLM/Epoch AI/Artificial Analysis、`3` 社区）和 `dimensions`（`planning_and_precision`、`agentic_coding`、`critique_discipline`：`strong|standard|weak|unknown`）跟踪各离散变体。未验证的字段保留为 `"unknown"`，并通过 `model-stats` 进行校准。

根据任务范围匹配推理强度（`low`、`medium`、`high`，或在多次失败后使用 `xhigh`）。附带具体来源展示定价、上下文窗口、视觉支持、配额和能力证据，然后通过 `ask_question` 确认所选模型与成本偏好，除非用户已在最初明确指定。

## 3. 只读仓库、Python 与镜像检查（Coordinator 或 explorer）

使用只读命令验证仓库布局、构建工具、`git status`（或非 Git 的 `--vcs snapshot` / `--frozen-paths` / `--denied-paths` 需求）和 Python 环境，不要进行任何修改或安装：

1. 检查 `CONDA_EXE`、`MAMBA_EXE`、`CONDA_PREFIX`、`VIRTUAL_ENV`、`PATH`、`~/.conda/environments.txt`、Conda/Miniforge 目录、`uv`、`poetry`、`pipenv` 以及 `.venv`/`venv`，不要执行 `conda init`。
2. 使用 `-B` 运行 Python（不生成 `__pycache__`）。优先选用 `.venv` 或命名环境，而非 `base`。
3. 仅在需要安装包、当前未配置镜像源且实时地理位置检测（`https://www.cloudflare.com/cdn-cgi/trace` 返回 `loc=CN` 或 `https://ipinfo.io/country` 返回 `CN`）确认位于中国大陆时，才提供国内镜像源（绝不要根据时区或区域设置推断）。如果上述检测被阻断，仅当 `https://pypi.org/simple/` 超时时才提供镜像源。

## 4. Explorer 允许清单与摘要

- **读取允许清单**：你的任务简报、仓库（只读），以及用于获取定价、上下文窗口和能力事实的只读 `~/.gemini/config/swarm-teamwork/model-catalog.json`（Windows：`%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`）（绝不读取 `archive/`）。
- **写入边界**：仅写入 `<artifact_dir>/tmp/env-summary.md`；严禁对仓库进行任何修改、安装软件包或变更跟踪器状态。
- **输出**：作为 Block A `explorer`，将仓库布局、Python 命令以及定价/上下文事实写入 `<artifact_dir>/tmp/env-summary.md`，向 `@coordinator` 发送 2 至 5 行的 `[done]` 回执，并调用 `swarm_wait`。
