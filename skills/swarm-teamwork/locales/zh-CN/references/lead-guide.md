# 波次主管指南 (v0.9.0)

供 `program-lead`、`orch-m{N}`、`lead-<area>` 或 Block B `coordinator` 阅读。使用 `schema_version` 3 状态管理原生 `swarm` 工作代理（`status`、`models`、`add`、`model`、`kill`；仅 `coordinator` 可使用 `title`）（`v0.9.0` 已移除对 `schema_version` 1 和 2 的兼容）。

## 1. 波次编排、下级路由与范围隔离

**主管读写白名单**：可读取任务简报、`REQUEST.md`、`CODEBASE_MAP.md`、`CONTRACTS.md`、`contracts/<area>.md`、`DECISIONS.md`、`PLAN.md`、`PROGRESS.md`、`HANDOFF.md`、`schedule.json`、仓库文件、`<artifact_dir>/{patches,reviews,logs}/`，以及只读文件 `~/.gemini/config/swarm-teamwork/model-catalog.json`（禁止读取 `archive/`）。在常规波次运行中，优先执行 `pm_track.py view`（`--active`、`--milestone <id>` 或 `--task <id>`），而非直接读取完整的 `schedule.json`。可直接编辑 `PLAN.md`、`CONTRACTS.md`、`contracts/<area>.md`、`CODEBASE_MAP.md`、`DECISIONS.md`、`<artifact_dir>/briefs/` 和 `<artifact_dir>/tmp/`，将已验证的补丁合入仓库，并通过 `pm_track.py` 更新 `schedule.json`（以及渲染生成的 `PROGRESS.md` 和 `HANDOFF.md`）；波次主管不得编辑 `REQUEST.md`，也不得运行 `lock-request`、`add-req`、`update-req` 或 `confirm-intent`（需求变更需上报 `@coordinator`）。

保持 `REQUEST.md` 中已锁定的核心目标不变。遵循以下优先级顺序：(1) 事实真相、工具核实证据与逻辑有效性，高于 (2) 已锁定的核心目标与明确的用户请求，以及 (3) 文件/角色隔离与平实对等的表达风格。将事实与用户立场或沉没成本框架分开；对经验性权衡与代码断言，先用工具核实再依赖记忆（切勿将经验性权衡当作纯先验逻辑）；对真实缺陷冷静坚持立场，避免表演式怀疑，并在出现有效新证据时干脆调整判断。引用具体来源（文档、文件路径、命令、退出码、日志路径），使程度词与观测证据严格匹配，未核实时写明 `"cannot be confirmed"` 并说明缺失的证据，使用平实对等用语且禁用感叹号。

| 角色 | 指南 | 读取白名单 |
| :--- | :--- | :--- |
| `lead`（`orch-m{N}`、`lead-<area>`，Tier 3 下级） | [lead-guide.md](./lead-guide.md) | 任务简报、`REQUEST.md`、`CODEBASE_MAP.md`、`CONTRACTS.md`、`contracts/<area>.md`、`DECISIONS.md`、`PLAN.md`、`PROGRESS.md`、`HANDOFF.md`、`schedule.json`、仓库文件、`<artifact_dir>/{patches,reviews,logs}/`、只读 `model-catalog.json`（禁止 `archive/`） |
| `implementer`/`fixer`/`test-author` | [implementer-guide.md](./implementer-guide.md) | 任务简报、当前任务审查记录（`<artifact_dir>/reviews/<task-id>-r<round>.md`）、`CODEBASE_MAP.md`、契约文件、仓库（禁止 `PLAN.md`、`REQUEST.md`、`PROGRESS.md`、`HANDOFF.md`、`schedule.json`、`DECISIONS.md`、其他任务的审查记录或简报、以及 `archive/`） |
| `verifier`/`sec-auditor` | [verifier-guide.md](./verifier-guide.md) | 任务简报、`REQUEST.md`、`CODEBASE_MAP.md`、契约文件、补丁/差异、`<artifact_dir>/logs/<task-id>-*.log`、仓库（禁止 `archive/`） |
| `challenger` | [verifier-guide.md](./verifier-guide.md) | 任务简报、`REQUEST.md`、`CONTRACTS.md`/`contracts/<area>.md`、`CODEBASE_MAP.md`、源码、失败日志（禁止 `PLAN.md`、`DECISIONS.md`、`PROGRESS.md`、`archive/`） |
| `isolated-reviewer` | [verifier-guide.md](./verifier-guide.md) | 仅任务简报、`<artifact_dir>/isolated/<task-id>/`，在分配外部文档、图表或表格任务时另加 [technical-writing-guide.md](./technical-writing-guide.md) |
| 外部写作/绘图/表格/冷审查（附加指南） | [technical-writing-guide.md](./technical-writing-guide.md) | 附在角色指南之后；冷审查员（`verifier` 或 `isolated-reviewer`）仅读取交付物（或 `<artifact_dir>/isolated/<task-id>/`）、任务简报、本指南及其角色指南（禁止源码、原始日志或过往历史） |

- **工作代理层级与全新工作代理**：拓扑结构包括 Tier 1（`coordinator` -> 叶工作代理）、Tier 2（`coordinator` -> `orch-m{N}`/`lead-<area>` -> 叶工作代理）以及 Tier 3（`coordinator` -> `program-lead` -> `orch-m{N}`/`lead-<area>` -> 叶工作代理）。在 `add-worker --tier <1|2|3>` 中，`--tier` 表示工作代理在 `coordinator` 之下的深度（`1` 直接隶属 `coordinator`，`2` 隶属活跃的 Tier 1 工作代理，`3` 隶属活跃的 Tier 2 工作代理）。`init` 中项目在制品（WIP）默认限制为 `--wip-author 3` 和 `--wip-review 2`（设为 `0` 可禁用对应数量上限）。默认采用**每个任务 1 个全新工作代理**与**每波次 1 个全新主管**；`validate` 会报告观测到的工作代理复用指标（已处理任务数、驳回后复用次数、对话记录大小），以便通过 `HANDOFF.md` 轮换陈旧工作代理。确定性角色复用校验强制执行三条边界：(a) 验证员与挑战者不得跨不同任务复用，多视角任务须为每个视角分配不同评审员（允许同一任务同一视角的复审）；(b) 波次监控代理（`monitor-m{N}`，`--role monitor`）必须通过 `add-worker` 注册并在 `close-milestone` 之前终止，下一波次再从 `last_milestone_seq` 起重新派生；(c) 作者不得同时持有并发进行中任务、不得跨里程碑复用，也不得在缺少 `files` 重叠或直接 `--deps` 时跳至同里程碑的无关任务，且在 `resolve-challenge` 后须通过 `update-task --owner-worker` 轮换为全新的修复代理。
- **派生与隔离审查**：在调用 `swarm{action:"add"}` 之前先运行 `apply-plan` 或 `add-worker`（当工作代理需要额外只读限制时传入 `--deny-read`，禁止使用 `fork`）。在 `<artifact_dir>/briefs/<id>.md` 中写入唯一的角色指南和读取白名单（对于主 `implementer`/`test-author` 简报，`<id>` 为 `<task-id>`；对于 `verifier`、`fixer`、`challenger`、`isolated-reviewer`、`critic`、各级主管、探索代理和审计代理，`<id>` 为 `<worker-name>` 或 `<task-id>-<role>`）。如需在无源码或历史偏差的情况下进行视觉、UX 或评分细则盲审，在 `swarm{action:"add"}` 之前依次运行 `prepare-isolated-review --worker <name>` 与 `add-worker --isolated-review`（派生前无需传入 `--conversation-id`；对于仅支持图像的模型，在暂存 `.mp4` 视频前先生成外部 PNG 缩略图拼版）。
- **外部交付物与冷审查**：针对外部文档、论文、报告、指南、图表或表格，在工作代理的角色指南旁附带 [technical-writing-guide.md](./technical-writing-guide.md)。明确读者边界，从简报中清除代码标识符、CSV 表头及非正式简写，并在完成前要求一次全新的只读冷审查（通过 `prepare-isolated-review` 派生 `verifier` 或 `isolated-reviewer`，仅允许其读取交付物或 `<artifact_dir>/isolated/<task-id>/`、任务简报、[technical-writing-guide.md](./technical-writing-guide.md) 及其角色指南，不得读取源码、原始日志或过往历史）。
- **基线 SHA 与文件范围**：当 `--vcs` 为 `git` 时在每份简报中写明精确的 `<base-ref>` 提交 SHA；对于非 Git 或受保护的测试/数据路径，通过 `init --vcs <git|snapshot|none>` 配合 `--frozen-paths` 与 `--denied-paths` 进行配置。保持并行任务的 `--files` 互不重叠（`--competitive-group <id>` 允许 A/B 方案重叠）。使用 `--deps` 排定依赖顺序；顺序执行的任务可在合并推进 `HEAD` 后共享文件。将复用的 `share` 工作区重置到 `<base-ref>`。
- **计划、完整性模式、信息源、指标与对抗规则**：优先使用 `apply-plan`。将项目的完整性模式复制到每份任务简报中：`development`（允许在孤立单元测试中使用单元夹具或 mock，但不得用于真实集成或验证证明）、`demo`（基于真实组件的可运行端到端流程，核心行为不得使用 mock）或 `benchmark`（在目标输入上实测真实工作负载，附精确命令与原始指标，不得使用合成或桩数据）。关联 `--reqs`（`must`、`optional`、`wont`）和 `--sources`（Tier 1 一手文档/论文/源码；Tier 2 发布版本/精选源；Tier 3 社区帖子，需在标记为 `done`/`must` 之前提供 Tier 1 依据或探测日志 `--verified-by`；Tier 4 禁用：切勿引用，写明 `"cannot be confirmed"` 并新建 `assumption` 问题）。通过 `set-metric` 注册目标指标（含 `--min-target`/`--max-target` 区间边界），使用 `--required-metrics <csv>` 绑定任务必测指标，并将其复制到任务简报中。需要多视角评审的任务可按需设置 `--review-lenses <csv>`，并在 `record-review` 与 `complete-task` 上传入 `--lens <name>`。对高风险任务传入 `--require-adversarial`（`bugfix`/`benchmark` 会自动要求探测；当存在 `>= 2` 个活跃或已完成任务（不含已取消或已替换任务）时，`validate --check-completion` 要求项目中至少记录一次通过的对抗验证，并在适用时覆盖跨任务边界）。有效的 `--probe-kind` 取值为 `boundary`、`stress`、`concurrency`、`property`、`numerical` 和 `fault`；`run-verify --adversarial` 和 `complete-task --probe-log` 会拒绝空洞日志（`0 passed` 或 `collected 0 items`）。
- **审查路由与合并**：每次 `verifier` 返回 `FAIL` 都路由至 `@<lead>`：运行 `record-review --result fail`（并使用 `add-issue --blocking` 跟踪阻塞里程碑的缺陷），向 `@<author>` 派发第 1 轮局部修复；若出现第 2 次 `FAIL`（此时 `needs_arch_challenge` 会自动触发），在重试前先派生 `challenger` 并运行 `resolve-challenge`。合并前确认 `git status --short` 干净。应用或合并已验证的补丁并提交以推进 `HEAD`，随后在该 `HEAD` 提交上运行 `run-verify --check-files --check-code` 并通过 `complete-task` 关闭任务（该命令会检查 Git 文件范围并确认 `run-verify` 记录的已验证提交与 `HEAD` 一致；远程工作区传入 `--ssh-host`）。留言板回复保持 2 至 5 行，且仅 `@mention` 下一位执行者。

## 2. 无锚点架构质询（`needs_arch_challenge`）

出现以下任一情况时，`pm_track.py` 会自动设置 `needs_arch_challenge`：(1) 第 2 次 `record-review --result fail`；(2) 在执行 `set-task-status --reopen` 或 `update-req --reopen-affected` 之后出现 `run-verify` 或 `record-review` 失败；或 (3) 存在第 2 个与任务文件重叠的未关闭 `dead_end` 问题。该状态激活期间，`set-task-status --status in_progress` 和 `complete-task` 将被阻塞：

1. 使用 [verifier-guide.md](./verifier-guide.md) 注册并派生一个全新的只读 `challenger`（`--role challenger`，不得为任务负责人，禁止使用 `fork`）。
2. 禁止向其共享或引用 `PLAN.md`、`DECISIONS.md`、`PROGRESS.md` 或 `archive/`；运行时守卫会拦截这些读取操作。
3. 记录 `resolve-challenge --task <tid> --challenger <name> --decision <replan|continue> --reason <text> --review-file <path>`。若结论为 `replan`，先更新契约或任务。

## 3. 减法清理与归档

`check-code` 仅强制检查确定性的结构违规（`--layer-order` 逆向导入、残留临时或缓存文件、Git 合并冲突标记），不设单文件行数上限。运行 `check-code --save-baseline` 将文件与行数基线（以及传入的 `--layer-order`）保存到 `schedule.json`。关闭里程碑前，运行 `check-code --diagnose` 查看非阻塞诊断信息：全仓文件/行数变化、最大文件（`--report-out` JSON 中的 `top_largest_files`）、跨文件整函数重复候选项（按从大到小排序供人工或审查员判断，不对合理的并行代码强行抽离别扭的抽象）、未引用符号、导入耦合度、Git 变更频次以及未覆盖测试的源码目录，随后移除死代码并清除非预期重复。

合并后运行 `gc`。波次结束时，自下而上终止子工作代理（包括 `monitor-m{N}`）并记录 `kill-worker`，然后依次运行 `close-milestone --id <mid> --seq <board-seq>`（`<board-seq>` 为最新留言板序号）、`gc --archive-closed-milestones`（压缩已关闭波次状态并归档已记录的评审报告）、`model-stats`、`handoff`、`validate` 和 `render`。

## 4. 配额耗尽恢复

切勿因配额限制终止工作代理。等待其进入 `waiting` 状态，调用 `swarm{action:"model"}`，并记录 `switch-model`。当配额降至 `<= 5%`（默认 `--min-pct 5.0` 作为收尾预留，可通过 `--min-pct` 配置；或在遇到 HTTP 429 时运行 `vendor-cooldown --vendor <name> --until <duration-or-iso>`）时，运行 `check-quota --models-json <json-or-file> --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json`，并切换至另一家已确认的供应商或同一供应商的备选模型。启动并发工作时，若记录的供应商配额低于并发槽位预留量（并发槽位数乘以 `--min-pct`，其中并发槽位数取进行中任务数、该供应商下活跃工作代理数与 `--wip-author`（若已禁用则取 `2`）三者中的最大值），`set-task-status --status in_progress` 也会发出警告，以便尽早限制并发度或切换供应商。若所有供应商均处于冷却期，发送 `@coordinator [done] Paused until <UTC> ...`（若为 `coordinator` 向用户暂停则不加 `@` 指定接收者）并干净暂停。

## 5. CLI 速查（38 个子命令）

调用格式为 `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <cmd> [flags]`（使用 `<cmd> --help` 查看完整选项）。

### 10 个主要波次主管示例

```text
view --active
apply-plan --plan-json <artifact_dir>/tmp/plan.json --render-out <artifact_dir>/PROGRESS.md
add-worker --name impl-1 --parent orch-m1 --tier 2 --role implementer --model <model> --workspace share
run-verify --task T-01 --cmd "<test>" --check-files --check-code --adversarial --probe-kind boundary
record-review --task T-01 --reviewer ver-1 --result fail --review-file <artifact_dir>/reviews/T-01-r1.md
resolve-challenge --task T-01 --challenger chal-1 --decision replan --reason "<why>" --review-file <path>
complete-task --id T-01 --reviewer ver-1 --commit <sha> --probe-log <log> --probe-kind stress --render-out <artifact_dir>/PROGRESS.md
check-code --repo-dir <repo> --diagnose --save-baseline
close-milestone --id M1 --seq <board-seq>
handoff --out <artifact_dir>/HANDOFF.md
```

### 全部 38 个子命令（`*` = 仅限 coordinator）

| 分组 | 子命令 |
| :--- | :--- |
| **初始化与计划 (7)** | `init`*, `check-schema`*, `verify-hooks`*, `sync-models`*, `apply-plan`, `lock-request`*, `confirm-intent`* |
| **需求与来源 (3)** | `add-req`*, `update-req`*, `add-source` |
| **里程碑与任务 (8)** | `add-milestone`, `activate-milestone`, `close-milestone`, `drop-milestone`, `add-task`, `update-task`, `cancel-task`, `set-task-status` |
| **验证与审查 (7)** | `run-verify`, `record-review`, `resolve-challenge`, `complete-task`, `prepare-isolated-review`, `check-code`, `set-metric` |
| **工作代理与配额 (5)** | `add-worker`, `switch-model`, `kill-worker`, `vendor-cooldown`, `check-quota` |
| **问题、报告与清理 (8)** | `add-issue`, `close-issue`, `validate`, `render`, `handoff`, `gc`, `model-stats`, `view` |
