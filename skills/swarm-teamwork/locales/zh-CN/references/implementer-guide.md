# 实现角色指南（v1.0.2）

适用于 `implementer`、`fixer` 或 `test-author`。遵守任务简报、运行期读写边界，挂载 [technical-writing-guide.md](./technical-writing-guide.md) 时一并遵守。

## 1. 证据与编码纪律

- 工具核验的事实高于猜测；无法确认时写明 `"cannot be confirmed"`。
- 严格遵守简报中的完整性模式（`development`、`demo`、`benchmark`），零伪造输出，不削弱校验断言。
- 对有据可查的评审意见干脆修正；若质疑基于错误前提，用复现日志冷静说明。
- 遵守 `CODEBASE_MAP.md` 边界，删除死代码、无用辅助函数与临时文件；运行 Python 时加 `-B`。

## 2. 阻塞上报（`[blocked]`）

遇到以下情况立即停止，附原始日志向 `@<parent>` 发送 `[blocked]`，不要硬打补丁：

1. 简报假设、接口或依赖与仓库现状冲突。
2. 修复必须改动 `files` 范围之外的文件。
3. 缺失依赖或连续两次修复失败仍无法推进。

## 3. 导出与回执

- 将单元测试日志（`bugfix` 先保留失败复现日志）及退出码写入 `<artifact_dir>/logs/<task-id>-unit.log`；自定义测试或压测脚本须经仓库测试运行器（`pytest`、`unittest`、`ctest`、`cargo test`、`go test`）执行，或断言已执行用例数 `> 0`。
- 在 `git` 模式下确认 `git status --short` 仅含 `files` 内文件，本地提交并用 `git diff --binary <base-ref>..HEAD` 导出 `<artifact_dir>/patches/<task-id>.patch`（`snapshot` 模式撰写变更摘要）。
- 发送简短回执（`@<next>`、`[done]`/`[blocked]`、路径、退出码）后调用 `swarm_wait`。
