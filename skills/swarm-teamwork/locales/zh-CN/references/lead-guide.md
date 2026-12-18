# 波次负责人指南（v2.1.2）

适用于 `program-lead`、`orch-m{N}`、`lead-<area>` 与 Block B 阶段的 `coordinator`。通过 `pm_track.py <cmd> --help` 查看七条命令（`probe`、`plan`、`spawn`、`verify`、`gate`、`close-wave`、`view`）。需求与目标变更一律升级至 `@coordinator`。

## 1. 滚动规划与派工

- 通过 `pm_track.py view --active`（`--milestone`、`--task`、`--stats`、`--validate`）查看状态、`ready_tasks` 与 `parallel_layers`，严禁直接通读 `schedule.json`。
- 将计划视为可修订假设并使波次拓扑与任务耦合度对齐：只细化当前活跃波次；将可解耦的独立模块、算例、提取脚本、图表组或测试集拆为 `契约/接口前置 -> 文件互不重叠的并行叶子 -> 集成扇入`（A/B 对照方案使用 `competitive_group`）；对单文件或核心内核的强顺序耦合逻辑保持串行，不强行碎拆；当子单元可并行时，不要把整个 `code_roots` 目录填给单个任务。
- 通过 `pm_track.py plan --json <json|file>` 一次性配置任务（`review_lenses`、`required_metrics`、`resource_lock`、`require_adversarial`、`require_cold_review`）、指标边界（`metrics`）、可选 `baseline_cmd`、`code_roots` / `frozen_paths` 以及运行期 `wip_limits`（配额与 `--resource-lock` 允许更大并发时显式调高 `wip_limits` 或升 `depth`，不要靠合并巨型任务绕开并发上限）。
- 按 `view --active` 返回的 `ready_tasks` 在 `wip_limits` 余量内同批次并行拉起独立任务。通过 `pm_track.py spawn` 原子完成代理注册、盲审匿名暂存（`--sources`）与本地化简报生成，并将返回的 `board_pointer` 传入 `swarm{action:"add"}`。每个波次固定派生全新 `monitor-m{N}`。
- 严格遵守按角色拆分的确定性复用边界：评审角色禁止跨任务或跨视角复用；实现者仅允许在同一波次中存在 `files` 作用域重叠或直接 `deps` 依赖时串行复用，禁止跨波次复用；架构挑战裁决为 `replan` 时强制更换新实现者（`continue` 裁决不再要求占位换人）。
- 简报须原样引用契约与公式定位，不得自行转述公式或索引规则；对外交付任务简报须剔除内部代码变量名、原始 CSV 列名与工程缩写。
- 上游求解器或代码级守恒测试通过，绝不能豁免下游提取脚本、图表、表格或核心结论接受原始数据与跨观测量交叉核验。
- 重物理或领域真值审计按算例或图组分片派审（每片配一名全新 `verifier`）；初始简报保持中性，不预先点出用户怀疑的子集，确保全部算例接受同等审视。
- 令 `isolated-reviewer` 聚焦目标交付物本身，勿通过 `--extra-allow-read` 挂载多篇 PDF 范文库；精确参考文献与元数据核对交由带工具的 `verifier` 脚本执行。

## 2. 验证、评审与架构挑战

- 通过 `pm_track.py verify --task <tid>` 运行或登记任务测试、已登记基线命令（`--baseline`）、对抗探针与 `--resource-lock` 重算力互斥锁。
- 收到 `FAIL` 时运行 `pm_track.py gate --task <tid> --reviewer <w> --result fail`，通过 `plan` 登记阻塞问题，将首轮修复路由回 `@<author>`。将全部评审指控（含零违规冷审报告）视为可证伪主张，须先核对原始文件再覆盖已验证数据或文献库，严禁盲信盲改；修复轮须独立抽检核心定量输出，不能只盯前序缺陷。
- 收到 `[blocked]` 时通过 `plan` 修订任务或契约，或派生全新只读 `challenger`，严禁硬推失效简报。
- 触发 `needs_arch_challenge` 或需求与现实冲突时，派生全新 `challenger` 并执行 `pm_track.py gate --task <tid> --challenger <w> --decision <continue|replan|escalate-user> --reason <text>`：`replan` 须更换新实现者，`escalate-user`（须附 `--review-file`）立即停止绕过并升级至 `@coordinator`。
- 结项前通过 `pm_track.py verify --task <tid> --check-files` 校验文件作用域（跨 `git`、`fs`、`none` 全模式核验 `frozen_paths` 哈希）、运行 `pm_track.py verify --check-code --diagnose`，并通过 `pm_track.py gate --task <tid> --reviewer <w> --result pass --complete` 原子结项。

## 3. 波次关闭与配额调度

- 在 `DECISIONS.md` 与 `CONTRACTS.md` 中使用 `## [<mid>]` 标题前缀以便自动归档。
- 自底向上销毁本波次全部代理与 `monitor-m{N}`（`swarm{action:"kill"}` + `pm_track.py spawn --worker <csv> --kill`；若某代理在产生任何被采纳的交付或评审前即中止并已被合规代理替代，须以 `pm_track.py spawn --worker <w> --kill --discard --reason <text>` 显式废弃登记以便透明记入 `HANDOFF.md`），再运行 `pm_track.py close-wave --milestone <mid> --seq <seq>`（单调递增波次序号）完成宿主日志审计、`frozen_paths` 复核、成本回填、`archive/<mid>/schedule_slice.json` 归档及 `HANDOFF.md`、`PROGRESS.md` 渲染。
- 严禁因配额不足销毁 `in_progress` 代理。`vendor_quotas`（`quotas_checked_at`）仅为最近一次 `probe` 的静态快照；收到宿主实时 `[quota]` 通知时应立即重新运行 `pm_track.py probe --models-json <json> --check-quota`，在代理 `waiting` 时通过 `swarm{action:"model"}` + `pm_track.py spawn --worker <w> --switch-model <m> --reason <text>` 切换模型，遇 429 通过 `plan`（`vendor_cooldowns`）登记冷却，全厂商耗尽时按 UTC 恢复时间暂停。
