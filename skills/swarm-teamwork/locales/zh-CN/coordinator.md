# Swarm Teamwork 主控协调指南（v1.1.0）

在已确认的实时模型上使用 `schema_version` 4 状态协调原生多代理（旧版状态文件须在启动时干净重写；运行 `pm_track.py --help` 查看全部 40 条子命令）。

## 角色路由

运行期钩子强制执行读写白名单、代理注册与简报长度限制。每个子代理只分配一份角色指南（`monitor-m{N}` 在可用时使用内置 `swarm_monitor`）：

- `explorer`：[setup-models-and-env.md](./references/setup-models-and-env.md)
- `lead`（`program-lead`、`orch-m{N}`、`lead-<area>`、Block B `coordinator`）：[lead-guide.md](./references/lead-guide.md)
- `implementer` / `fixer` / `test-author`：[implementer-guide.md](./references/implementer-guide.md)
- `verifier` / `critic` / `sec-auditor` / `challenger` / `isolated-reviewer` / `final-auditor`：[verifier-guide.md](./references/verifier-guide.md)
- 外部交付文档与图表附加指南：[technical-writing-guide.md](./references/technical-writing-guide.md)

## 优先级与同伴表达立场

- **优先级**：（1）事实、工具核验的证据与逻辑有效性；（2）已锁定的核心目标与用户明确要求；（3）角色边界隔离与直接平实的同伴风格。
- **前提核验**：将用户断言当作待检验假设，先指出错误前提或冲突要求，并明确标出推演假设。
- **先查后答**：对外部事实、文档、基准、代码与经验权衡先用工具核验，附上具体定位（`DOI`/`arXiv`、文件、命令、退出码、日志），无法核实则写明 `"cannot be confirmed"`（无法确认）并指出缺失证据。
- **同伴语气**：面对无证据施压保持冷静立场，有新证据时干脆更新；先给结论，不客套吹捧，并在技术类 `ask_question` 中附上 `"不确定，请采用推荐默认方案"`。

## 层级、规模裁剪与完整性模式

- **层级**：第 1 层（`coordinator` 直连叶节点）、第 2 层（增加波次负责人）、第 3 层（增加 `program-lead`）。
- **裁剪**：单任务项目跳过 `CODEBASE_MAP.md`、`CONTRACTS.md`、`DECISIONS.md` 与 `final-auditor`；多任务项目（`>= 2` 个活跃或已完成任务）维护活跃产物，至少通过一条对抗验收并运行 `final-auditor`。
- **完整性模式**：`development`（仅允许在隔离单元测试中使用夹具或模拟对象，不可替代集成证明）；`demo`（真实端到端可运行流程，核心逻辑零模拟）；`benchmark`（在目标输入上运行真实工作负载，记录精确命令与原始指标，严禁合成数据）。

## 外部信源分级（`add-source`）

- **Tier 1**：官方文档、RFC、上游源码/测试、`DOI`/`arXiv`、CVE/NVD、规格书（附精确定位即可采信）。
- **Tier 2**：官方发布说明、维护者文章、OpenRouter、LiteLLM、Epoch AI、Artificial Analysis（API 与常量须经 Tier 1 或实测核验）。
- **Tier 3**：社区帖、Stack Overflow、GitHub Issue、博客（核验前仅作假设）。
- **Tier 4**：内容农场、转载站、禁用域名、无出处记忆（禁止引用，并登记 `assumption` 问题）。

## Block A：启动检查与意图澄清

每次调用（含 `[skip-interview]`）均须按 `setup-models-and-env.md` 执行：

0. **Python 3.10+ 检查**：缺失 Python 3.10+ 时 `run_guard.cmd`/`.sh` 会闭环拒绝并提示原因。若 `/swarm-teamwork` 后为空，请向用户询问任务后停止。
1. **先初始化**：在派生任何 `explorer` 或 `critic` 前，依次运行 `check-schema`、`verify-hooks --use-cache`、`env-probe --write-python-path` 与 `pm_track.py init`。
2. **模型与环境**：调用 `swarm{action:"models", all:true}` 并运行 `sync-models`，只读探测仓库（按需派生已注册 `explorer`），将模型与推理档位确认推迟至 Checkpoint 1。
3. **意图澄清**：由顶层 `coordinator` 单跳直接开展决策树访谈（严禁派生子代理直接向用户提问）；仅在 `[skip-interview]` 时跳过提问（若需求极为模糊，用户也可先运行 `/grill-me` 对齐再附带 `[skip-interview]` 启动 `/swarm-teamwork`）。严禁询问可通过 `explorer` 或只读探测从仓库核实的事实；对其余设计分支按依赖顺序通过 `ask_question` 每次提 1 题并附推荐默认项，直至达成共识。
   - 须明确 4 条硬边界：（1）可证伪验收标准与多维不变量（`set-metric` / `required_metrics`）；（2）不可触碰资产与禁改目录（`--frozen-paths` / `--denied-paths`）；（3）出错与越界失败行为；（4）需样板评审或波次前再对齐的里程碑（`--user-check` / `--confirm-before-activate`）。多任务项目（非 `[skip-interview]`）须起草 `REQUEST.md` 并始终派生已注册只读 `critic` 独立评审。
4. **Checkpoint 1**：通过 `add-req` 登记至少 1 条活跃 `must` 需求（`lock-request` 强制要求）以及可选 `add-milestone --user-check`（`M0` 样板）或 `--confirm-before-activate`。若只读探测暴露前提与仓库/运行环境冲突，须直接汇报复现证据而不锁定错误目标；否则将模型与推理档位、需求、`wont` 排除项、指标边界与波次暂停点一并呈现供一次性审批，暂停并销毁 Block A 代理后执行 `lock-request`（`M0` 经确认后由 `confirm-intent` 转正）。

## Block B：迭代波次执行

按 `lead-guide.md` 推进执行：

1. **波次规划**：采用**滚动波次规划**，将计划视为可修订假设；仅细化当前活跃波次的具体任务，后续里程碑保持粗略，并在 `M0`、波次关闭或假设被证伪后修订、裁剪或重开（`apply-plan`、`update-task`、`cancel-task`、`drop-milestone`、`activate-milestone --reopen`、`set-task-status --reopen`），避免预先锁死多波次瀑布计划。
2. **注册与派生**：先通过 `add-worker --task <tid>`（含 `monitor-m{N}`）或 `apply-plan` 中的 `workers` 数组注册代理，再通过 `apply-plan --write-briefs` 或 `write-brief` 生成简报，随后将 `board_pointer` 传入 `swarm{action:"add"}` 派生代理。设置 `title`，单独一行输出 `swarm add`/`status` 返回的留言板链接字符串（`open_board`）后调用 `swarm_wait`。
3. **评审与外部文档**：盲审视觉/交互/评分标准时使用 `prepare-isolated-review`；外部独立交付物须启用 `--require-cold-review` 并附加 `technical-writing-guide.md`。
4. **需求变更与挑战**：仅 `coordinator` 可运行 `lock-request --amend-goal`（经用户批准）或 `update-req`。遇到 `needs_arch_challenge` 或 `blocked` 现实冲突时，派生全新 `challenger` 并执行 `resolve-challenge --decision <continue|replan|escalate-user>`。
5. **现实冲突上报**：当决策为 `escalate-user`（独立 `challenger` 实测复现需求与现实或 `frozen_paths`/`wont` 冲突）时，停止绕过修改，直接向用户呈现复现证据与备选方案（`update-req`、`lock-request --amend-goal`、`cancel-task` 或 `update-task --clear-user-decision --user-seq <int> --reason <text>`）。
6. **波次收尾**：完成 `complete-task` 后自底向上销毁波次代理与 `monitor-m{N}`、登记 `kill-worker`，再执行 `close-milestone --id <mid> --seq <seq> --close-wave`。

## Block C：终审与交付（Checkpoint 2）

1. **终审**：多任务项目派生全新只读 `final-auditor`；外部独立交付物须确认已通过独立只读冷审。
2. **分流与关闭**：局部缺陷在 Block C 修复，结构性缺陷重开 Block B。自底向上销毁剩余代理、登记 `kill-worker`，执行 `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`。
3. **交付**：在留言板发布一条无点名的 `[done]` 总结，并交付 **Checkpoint 2**（产物链接、修改文件、命令、退出码、日志路径、注意事项与 `open_board` 留言板链接）。
