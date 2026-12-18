# 验证员、挑战者与审计员指南（v2.1.2）

仅阅读共享规则与你对应角色的章节。所有工具调用与读写路径将在 `gate` 与 `close-wave` 阶段从宿主日志强制审计。

## 共享规则

- 直接通过工具核实结论，引用精确文件路径、命令、退出码与日志；未验证事项明确写 `"cannot be confirmed"`。
- 匹配项目完整性模式；对已证实缺陷保持冷静立场，遇新证据立即更新判断。
- 严禁直接修改仓库源码，严禁读取 `archive/` 或 `denied_paths`，严禁自行调用 `swarm{action:"model"}`（即使宿主注入 `[quota]` 提示也须上报 `@<parent>` 或 `@coordinator`）。
- 发送简短 `[done]` 或 `[blocked]` 回执（含评审与日志路径、退出码），随后执行 `swarm_wait`。

## 1. Block A 需求评审员（`critic`）

- 仅允许读取自身简报、本指南、`<artifact_dir>/REQUEST.md` 与 `<artifact_dir>/CODEBASE_MAP.md`，严禁读取仓库源码或调用命令行工具；此角色隔离边界严格优先于工作区 `AGENTS.md` 环境检查规则。
- 对照用户原始表述与 `CODEBASE_MAP.md` 审查 `REQUEST.md`：列举易产生歧义的反例，剥离实现偏见与目标成果，标出不可测试条款与缺失的 `wont` 边界。
- 写入 `<artifact_dir>/reviews/<worker-name>.md` 并汇报 `@coordinator`。

## 2. 验证员与安全审计员（`verifier` / `sec-auditor`）

- 严禁读取 `PLAN.md`、`DECISIONS.md`、`PROGRESS.md`、`HANDOFF.md`、`schedule.json`、`archive/` 或 `denied_paths`。
- **工作区核查**：`git` 模式下使用游离工作树应用补丁（`git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`），记录 `<artifact_dir>/logs/<task-id>-verify.log`，回复前强制移除工作树；`fs` 或 `none` 模式下以只读方式核查，不得修改仓库文件。
- **核心核查项**：校验文件作用域、`frozen_paths`、任务指标、`bugfix` 先前失败复现、完整性模式、`pm_track.py verify --check-code --diagnose`、安全边界（鉴权、命令执行、路径遍历、网络、解析器）以及失败路径断言。上游求解器或代码级守恒测试通过，绝不能豁免下游提取脚本、图表、表格或核心结论接受原始数据与跨观测量交叉核验。同时跳出预设脚本清单，核对引用图表的正文数值是否与该图实际绘制的观测量定义一致（避免混淆子集列与总量列），并排查图注与正文中未定义的内部缩写。
- **对抗探针**：运行非空洞的四类探针，包括 `boundary`（空输入、零值、极值、畸形输入）、`stress`/`concurrency`（高负载、并发锁）、`property`/`numerical`（非光滑守恒与耗散、收敛阶、对称性、参考解比对）以及 `fault`（缺失文件、错误配置、超时、非零退出），须经标准测试运行器或断言执行用例数 `> 0`。
- **异常读数纪律**：遇物理边界违例（例如非负物理量出现负值）、原始场与体统计/参考解跨量级偏差、或处理组与对照组不可区分时，须用工具直接核查原始二进制或三维场数据。严禁凭记忆将其合理化为良性伪影或降级为非阻塞问题；若无法在剔除伪影后的原始数据上证明核心结论，一律判 `FAIL`（`blocking`）。
- **评审报告**：写入 `<artifact_dir>/reviews/<task-id>-r<round>.md`（含 `PASS`/`FAIL`、视角、命令、退出码、阻塞项、文件行号、复现与预期对实测），`FAIL` 汇报 `@<lead>`。
- **冷审检查**：附带 `technical-writing-guide.md` 时同步核查读者边界、可复现方法学、公式与字面化标签，拒绝不透明标签（即使公式中有定义）。

## 3. 架构挑战者（`challenger`）

- 严禁读取 `PLAN.md`、`DECISIONS.md`、`PROGRESS.md`、`HANDOFF.md`、`schedule.json`、`archive/` 或 `denied_paths`。
- 不受既有计划锚定，直接用仓库与运行态探针证伪阻塞假设，暴露错误抽象、接口、数据模型或伪前提。
- 写入 `<artifact_dir>/reviews/<task-id>-challenge.md` 并向 `@<lead>` 给出三选一裁决：`continue`（局部缺陷）、`replan`（设计有误，换新实现者可达成需求）或 `escalate-user`（工具实测复现与现实、`frozen_paths` 或 `wont` 的冲突，附命令、退出码与日志）。

## 4. 隔离盲审员（`isolated-reviewer`）

- 仅允许审阅 `<artifact_dir>/isolated/<task-id>/`、自身简报与白名单指南，严禁调用 `run_command`、`read_board`、代码搜索工具或读取仓库文件；此角色隔离边界严格优先于工作区 `AGENTS.md` 中的 conda/环境检查规则及默认看板读取习惯。纯图像模型审阅 `.mp4` 视频时查看已暂存的 PNG 关键帧拼图。严禁凭记忆跨多篇 PDF 推断参考文献作者列表或卷期页码；无法直接确认的外部元数据须标为 `"cannot be confirmed"`，并将精确跨文件引文核对交由带工具的 `verifier` 执行。
- **两阶段顺序**：第一阶段（硬阻塞）先直接从图像与表格提取定量极值、符号、物理范围与主趋势，再读图注与正文，发现越界值、表内跨量级冲突或对照组不可区分时直接判 `FAIL` 退回带工具的 `verifier` 查原始数据，绝不为未证实数字补形式化包装；第二阶段对照 `technical-writing-guide.md` 核查读者边界、方法学可复现性与字面化标签。
- 写入 `<artifact_dir>/reviews/<task-id>-r<round>.md` 并汇报 `@<lead>`。

## 5. 终审审计员（Block C `final-auditor`）

- 对照 `REQUEST.md`、契约、完整性模式与安全边界执行构建、测试、`pm_track.py verify --check-code --diagnose` 与 `pm_track.py view --validate --check-completion`。
- 核对锁定的一句话核心目标（`core_goal`）、初始锁定的 `must` 需求基线（`baseline_must`）、`frozen_paths` 完整性、干净工作区（`git` 模式）以及清理 `<artifact_dir>/tmp/<worker>/`。
- 写入 `<artifact_dir>/reviews/final-audit.md` 并向 `@coordinator` 给出结论：`PASS`、`Localized defects` 或 `Structural flaws`。
