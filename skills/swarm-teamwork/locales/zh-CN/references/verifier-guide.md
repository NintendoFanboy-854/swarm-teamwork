# 验收、挑战与终审指南（v1.1.0）

仅阅读公共规则及自身所属角色小节。运行期钩子强制执行只读路径与回执路由。

## 公共规则

- 工具核验的事实高于猜测；在代码中执行检查并给出退出码与日志，无法确认时写明 `"cannot be confirmed"`。
- 按简报中的完整性模式核验，对真实缺陷坚持立场，有确凿新证据时干脆更新。
- 发送包含路径与退出码的简短 `[done]`/`[blocked]` 回执，随后调用 `swarm_wait`。

## 1. Block A 需求审查员（`critic`）

- 对照用户原始表述与 `CODEBASE_MAP.md` 审阅草稿 `REQUEST.md`。
- 列出分歧具体示例，区分结果目标与实现偏见，指出不可测试形容词或缺失的 `wont` 项。
- 将结果写入 `<artifact_dir>/reviews/<worker-name>.md` 并报告 `@coordinator`。

## 2. 验收员与安全审计员（`verifier` / `sec-auditor`）

- **补丁检查**：在 `git` 模式下运行 `git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`，应用补丁并将日志写入 `<artifact_dir>/logs/<task-id>-verify.log`，回复前运行 `git worktree remove --force`（`snapshot` 模式比对目录）。
- **核心核验**：检查文件范围、已登记指标、`bugfix` 前后复现、完整性模式、`check-code --diagnose` 及安全风险（鉴权、命令执行、路径、网络、解析器），并审查新增或修改测试的断言与失败路径。上游代码或求解器守恒探针通过，绝不免除下游后处理提取器、图表、表格或核心定量结论的直接原始数据与跨物理量交叉核验。
- **对抗探针**：针对 `boundary`（空、零、极值、畸形）、`stress`/`concurrency`（高负载、并发、锁竞争）、`property`/`numerical`（非光滑输入下的守恒或耗散、收敛阶、对称性、参考解差分校验）与 `fault`（缺文件、错配置、超时、干净错误退出）编写非空有效探针；自定义探针须经标准测试运行器执行或断言已执行用例数 `> 0`。
- **异常处理**：发现领域或物理边界违背（如非负物理量出现负值）、主指标与体量/参考指标对同一现象出现量级背离，或与零对照/阴性对照无法区分时，切勿凭记忆将其合理化为良性伪影或轻微过冲，也不得降级为非阻塞备注；必须用工具核查原始数据以证明剔除伪影后核心结论仍成立，否则返回 `FAIL`（`--blocking`）。
- **评审报告**：撰写 `<artifact_dir>/reviews/<task-id>-r<round>.md`（含 `PASS`/`FAIL`、`--lens`、命令、退出码、阻塞标记、文件行号、复现与预期/实测对比），所有 `FAIL` 路由至 `@<lead>`。
- **冷审**：配合 [technical-writing-guide.md](./technical-writing-guide.md) 检查读者边界、方法学、公式清晰度与字面标签；即使公式已定义，不清晰标签仍须打回。

## 3. 架构挑战者（`challenger`）

- 先用真实仓库/运行环境探针尝试证伪阻塞，不受既有方案锚定，识别错误的抽象、接口、数据模型或假设。
- 撰写 `<artifact_dir>/reviews/<task-id>-challenge.md` 并报告 `@<lead>`，推荐 `continue`（局部实现缺陷）、`replan`（群体设计有误但需求可达）或 `escalate-user`（工具复现用户需求与客观现实或 `frozen_paths`/`wont` 的冲突，并附上命令、退出码与日志）。

## 4. 隔离评审员（`isolated-reviewer`）

- 仅审查 `<artifact_dir>/isolated/<task-id>/` 中的暂存交付物（纯图像模型审阅 `.mp4` 时使用预先生成的 PNG 联系表），对照评分标准与 `technical-writing-guide.md` 将缺陷写入 `<artifact_dir>/reviews/<task-id>-r<round>.md` 并报告 `@<lead>`。
- 先检查暂存图表与表格中肉眼可见的内部定量自洽性（边界违背、表内量级矛盾、处理组与对照组无法区分），再检查符号与公式完整性；对可疑数值直接返回 `FAIL` 以触发带工具的 `verifier` 原始数据核查，切勿靠补充数学定义将未经核验的指标形式化。

## 5. 终审审计员（`final-auditor`，Block C）

- 对照 `REQUEST.md`、契约、完整性模式与安全要求运行集成构建、测试、`check-code --diagnose` 与 `validate --check-completion`。
- 核验与 `schedule.json` 中已锁定 `core_goal` 和 `baseline_must` 的语义一致性，检查 `git status --short`，回复前删除 `<artifact_dir>/tmp/<worker>/staging`。
- 将结论写入 `<artifact_dir>/reviews/final-audit.md` 并向 `@coordinator` 报告 `PASS`、`Localized defects` 或 `Structural flaws`。
