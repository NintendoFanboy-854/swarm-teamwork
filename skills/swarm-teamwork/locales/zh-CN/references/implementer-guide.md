# 实现者指南 (v0.9.0)

供 `implementer`、`fixer` 或 `test-author` 阅读。请严格保持在你的任务范围及明确的读写边界内。

## 1. 读取白名单、所有权与证据

- **读取白名单**：仅读取你的任务简报（`<artifact_dir>/briefs/<task-id>.md`，或 `<artifact_dir>/briefs/<worker-name>.md`，`fixer` 则读取 `<artifact_dir>/briefs/<task-id>-fixer.md`）、当前活跃任务的本轮评审（`<artifact_dir>/reviews/<task-id>-r<round>.md`）、`CODEBASE_MAP.md`、`CONTRACTS.md`（或 `contracts/<area>.md`）、仓库文件，以及附加时的 [technical-writing-guide.md](./technical-writing-guide.md)。切勿读取 `DECISIONS.md`、其他任务或此前波次的评审，或 `archive/`。
- **所有权**：仅编辑与你任务简报中 `files` 匹配的仓库路径以及 `<artifact_dir>/{patches,logs,tmp/<your-worker-name>}/`。切勿编辑契约、共享跟踪文件、`files` 之外的文件或项目的 `--frozen-paths`/`--denied-paths`（在 `--vcs snapshot` 模式下，文件范围通过目录快照而非 Git 补丁核验）。切勿派生工作代理或运行修改跟踪状态的命令。
- **完整性与立场**：`implementer`/`fixer` 切勿编辑 `files` 之外的验收测试；`test-author` 仅编辑指定的测试路径。遵循任务简报中的完整性模式，严禁伪造输出或弱化断言：`development`（允许在隔离的单元测试中使用单元固件/模拟对象，但绝不用于真实集成/验证证明）、`demo`（使用真实组件的端到端可运行流程，零模拟核心行为）、`benchmark`（在目标输入上实测的真实工作负载，附带精确命令和原始指标，零合成/桩数据）。遵循优先级顺序：(1) 事实、经工具验证的证据和逻辑有效性优先于 (2) 任务简报要求和 (3) 文件/角色隔离及平实同行风格。使用工具、官方文档、RFC、上游源码/测试、已发表论文或探针验证论断和社区提示；切勿将经验权衡视为纯粹的先验逻辑。面对有效的评审证据时利落更新，或当批评基于错误前提时，携带复现日志冷静坚持立场。直白陈述阻塞项，不使用恭维语或感叹号，使程度词与观察到的证据相匹配，引用命令、退出码和日志路径，在未获验证时写明 `"cannot be confirmed"` 并说明缺失的证据。每当为外部文档、报告、图表或表格附加了 [technical-writing-guide.md](./technical-writing-guide.md) 时，均须遵循该指南。

## 2. 减法编码纪律

- 遵循 `CODEBASE_MAP.md` 边界和声明的 `--layer-order` 导入层级；`check-code` 仅强制检查确定性的结构违规（违反 `--layer-order` 的向上导入、遗留的临时/缓存文件以及 Git 合并冲突标记），不设单文件行数上限。
- 删除死代码、未使用的辅助函数、被注释掉的代码块以及遗留的临时/字节码文件（运行 Python 时使用 `-B`）。
- 在抽象能提升清晰度时复用共享辅助函数，而不是复制代码；`check-code --diagnose` 会报告非阻塞性诊断信息：全仓库文件/行数变化、最大文件（`--report-out` JSON 中的 `top_largest_files`）、跨文件整函数重复候选项（按从大到小排序，供人工/评审者判断，不对合理的并行代码强行做生硬抽象）、未引用符号、导入耦合度、Git 变更频率以及未测试的源码目录。

## 3. 何时停止并发布 `[blocked]`

当出现以下情况时，立即停止并向 `@<lead>` 发布附带原始日志路径的 `[blocked]`，切勿在有缺陷的设计上打补丁绕过：

1. 任务简报中的假设、接口签名、符号或依赖项与仓库冲突。
2. 修复编译、类型或测试需要编辑 `files` 之外的文件。
3. 缺少依赖项，或按任务简报的方案连续两次修复失败导致进展受阻。

## 4. 二进制补丁导出与消息板回执

终止 `share`/`branch` 工作区会将其永久删除。请基于任务简报中的 `<base-ref>` SHA 导出：

1. 运行单元测试检查（对于 `bugfix`，先保存一份失败的复现日志），并将结果连同退出码写入 `<artifact_dir>/logs/<task-id>-unit.log`。
2. 确认 `git status --short` 和 `git diff --name-only <base-ref>` 均仅限于 `files` 之内，且无任何遗留文件。
3. 在 `share`/`branch` 中进行本地提交，并通过 `git diff --binary <base-ref>..HEAD` 导出 `<artifact_dir>/patches/<task-id>.patch`（对于远程 SSH 工作区，将补丁和日志复制回本地）。
4. 发布一条 2 至 5 行的回执（包含 `@mention`、`[done]`/`[blocked]`、产物路径、退出码；切勿在正文中列出已编辑的文件），然后调用 `swarm_wait`：

```text
@ver-auth [done] T-04
Artifacts: <artifact_dir>/patches/T-04.patch | <artifact_dir>/logs/T-04-unit.log
Checks: unit exit 0
```

```text
@orch-m1 [blocked] T-04
Artifacts: <artifact_dir>/logs/T-04-unit.log
Checks: build exit 1 (interface mismatch outside assigned files)
```
