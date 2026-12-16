# 波次负责人指南（v1.1.0）

适用于 `program-lead`、`orch-m{N}`、`lead-<area>` 或 Block B `coordinator`。运行 `pm_track.py <cmd> --help` 查看全部 40 条子命令；需求或核心目标修改须上报 `@coordinator`。

## 1. 规划与简报

- 使用 `pm_track.py view --active`（或 `--milestone`/`--task`）查看状态，替代直接读取完整 `schedule.json`。
- 将计划视为可修订假设：仅细化当前活跃波次的具体任务，保持并行任务 `--files` 互不重叠（并行 A/B 探索使用 `--competitive-group <id>`），共享文件任务通过 `--deps` 排定先后。
- 默认一任务一全新代理、一波次一全新负责人；结合 `validate` 复用指标与 `HANDOFF.md` 轮换长会话代理。
- 在 `add-task` / `apply-plan` 中：多视角评审传入 `--review-lenses <csv>`，高风险任务传入 `--require-adversarial`，外部交付物传入 `--require-cold-review`，必检指标传入 `--required-metrics <csv>`，重算力串行化传入 `--resource-lock <name>`。
- 通过 `set-metric --name <n> [--min <v>] [--max <v>]` 登记指标阈值（大型参数扫描或正/反适用域矩阵保留为目标仓库测试套件，经 `set-metric` 汇总）。先通过 `add-worker --task <tid>`（或 `apply-plan` 的 `workers` 数组）注册代理，再运行 `apply-plan --write-briefs`（任务 JSON 键 `external_deliverable`）或 `write-brief --external-deliverable` 生成简报，最后将返回的 `board_pointer` 传入 `swarm{action:"add"}` 派生代理。
- 简报中直接引用契约或公式的精确位置，勿转述公式或索引规则；派发外部交付物简报前清除原始代码标识符、CSV 列名与非正式缩写。
- 上游代码或求解器守恒探针通过，绝不免除下游后处理提取器、图表、表格或核心定量结论的直接原始数据与跨物理量交叉核验。
- 将高风险数据或领域事实审计拆分为小型交付批次（每批派生全新 `verifier`，避免 1 名事实审计员被多名呈现视角评审员淹没）；初始审计简报中省略用户怀疑的子集，使未提及输出获得同等审查。

## 2. 评审、架构挑战与合入

- 收到 `FAIL` 时运行 `record-review --result fail`，用 `add-issue --blocking` 记录阻塞缺陷，并将第 1 轮局部修复派回 `@<author>`；修复轮复审须附带对核心定量输出的独立抽检，不得仅核对前序缺陷清单。
- 收到实现者因假设证伪或缺失依赖上报的 `[blocked]` 时，修订任务或契约（`update-task`、`add-task`、`cancel-task`、`drop-milestone`、`set-task-status --reopen --reason`），或在怀疑需求与现实冲突时派生只读 `challenger`，切勿强推原简报。
- 触发 `needs_arch_challenge` 或 `[blocked]` 现实冲突时派生全新 `challenger`，审阅其报告并运行 `resolve-challenge --decision <continue|replan|escalate-user>`（选 `replan` 时先更新契约或任务；选 `escalate-user` 须附 `--review-file`，并锁定 `awaiting_user_decision` 交由 `@coordinator` 上报用户）。
- 合入前确认 `git status --short` 干净，合入提交以推进 `HEAD`，运行 `run-verify --check-files --check-code [--resource-lock <name>]`（重型构建或求解器可选）后执行 `complete-task`。

## 3. 清理、关闭波次与配额恢复

- 关闭波次前运行 `check-code --diagnose`，删除死代码并清理无意重复，不强行制造生硬抽象。
- 在 `DECISIONS.md` 与 `CONTRACTS.md` 中为波次相关小节添加 `## [<mid>]` 前缀，以便 `close-milestone --id <mid> --seq <seq> --close-wave` 自动归档已关闭波次小节；自底向上销毁波次代理与 `monitor-m{N}` 并登记 `kill-worker`。
- 切勿因配额限制销毁代理。待其进入 `waiting` 后调用 `swarm{action:"model"}` 并运行 `switch-model`。余量 `<= 5%` 时运行 `check-quota`，遇到 HTTP 429 时运行 `vendor-cooldown`；所有供应商均处于冷却期时发布附带 UTC 恢复时间的暂停通知。
