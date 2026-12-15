# Swarm Teamwork

[English](README.md) | 简体中文

Swarm Teamwork 是一个面向 Google Antigravity 原生多代理（`swarm`）的迭代软件工程插件，支持按项目规模在 1 至 3 层代理结构间弹性切换：第 1 层（`coordinator` 直连执行与验收代理）、第 2 层（`coordinator` 到波次负责人再到叶节点代理）以及第 3 层（`coordinator` 到 `program-lead` 再到波次负责人与叶节点代理）。

每次启动都会核验 `schema_version` 3 状态文件，通过 `verify-hooks --use-cache` 验证运行期读写边界钩子，同步实时可用模型元数据，并在规划前确认模型分配。每个子代理只接收一份对应角色指南和显式产物读白名单，由 `pm_track.py` 统一管理有向任务图、需求变更返工范围、对抗式验证、架构挑战评审与仓库代码结构诊断。

## 定位与边界

**适用场景：**

- **中大型多模块软工与数值求解器项目**：适用于需要任务依赖调度、严格文件所有权隔离、独立对抗验收与可复现验证记录的多文件功能开发、渐进式重构以及科学计算/工业求解器代码库（支持 Python、C/C++/CUDA、Rust、Go、JavaScript/TypeScript、Fortran、Julia）。
- **按任务量自适应裁剪**：单任务项目自动跳过可选规划文档与 `final-auditor`；多任务项目按需展开至 2 层或 3 层多波次协作。
- **代码级本地化技能路由**：Antigravity 的 `PreToolUse` 钩子（`swarm_guard.py`）在 Python 代码中检测用户提示词语言，并将对 `SKILL.md` 与 `references/*.md` 的读取透明重定向至 `skills/swarm-teamwork/locales/<locale>/` 下的原生译文包（当前包含默认 `en` 与 `zh-CN` 简体中文），无需在技能正文内添加提示词级翻译指令。

**明确边界（不做什么）：**

- **不适合简单单文件小改或纯问答**：对一行修复或普通咨询拉起多代理编排只会增加额外开销。
- **不是学科专属求解器或形式化证明器**：`check-code` 只强制拦截确定性结构违例（`--layer-order` 反向导入、临时/缓存残留文件、Git 合并冲突标记），其余指标（全库文件行数变化、最大文件、跨文件整函数重复候选、未引用符号、导入耦合、Git 变更热点、无测试源码目录）均为非阻塞诊断。物理与数值正确性（如制造解 MMS、守恒律、收敛阶）或业务合规性仍由项目自身测试、基准和指标接入 `run-verify` 与 `set-metric` 验证。
- **不是完整的多语言编译器或 AST 工具链**：全部脚本仅依赖 Python 3.10+ 标准库，零第三方依赖。Python 端使用标准库 `ast`；花括号语言（C/C++/CUDA、JS/TS、Rust、Go）采用确定性注释、原始字符串与花括号扫描，不做启发式局部变量改名归一化或 `#ifdef` 宏预处理。
- **不内置托管后端或模型密钥**：运行需具备 Antigravity 原生 `swarm` 工具、Python 3.10+ 与 `git`，模型调度直接使用当前 Antigravity 会话中已可用的实时模型。

## Schema v3 升级说明

`0.9.0` 版本使用 `schema_version` 3，不再向后兼容 `schema_version` 1 和 2 格式的 `schedule.json` 与 `model-catalog.json`。启动时请运行 `pm_track.py check-schema` 列出过期字段或版本，由 `coordinator` 在正式开工前干净重写为 `schema_version` 3。

## 包含内容

- [SKILL.md](skills/swarm-teamwork/SKILL.md)：`/swarm-teamwork` 主控协调指南，涵盖角色路由表与读白名单、单任务与多任务裁剪规则、四级外部信源分层、Block A 启动与意图澄清、Block B 多波次执行、需求返工控制、无锚定架构挑战评审与 Block C 终审收尾。
- 5 份参考指南（位于 `skills/swarm-teamwork/references/`，包含 4 份角色指南与 1 份按需加载的外部技术写作与冷审指南）：
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md)：Block A 启动与 `explorer` 指南，覆盖 `check-schema`、`verify-hooks --use-cache`、`sync-models`、`vendor_cooldowns`、只读 Python 环境探测与按需镜像判断。
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md)：波次负责人指南，覆盖默认一任务一全新代理、基准提交 SHA 交接、`needs_arch_challenge` 与 `resolve-challenge`、减法式 `check-code --diagnose` 清理、配额耗尽恢复、10 条常用命令示例及全部 38 条 CLI 子命令速查。
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md)：实现角色指南，覆盖严格文件所有权、减法编码纪律、`[blocked]` 升级条件、`--binary` 补丁导出及 2 至 5 行留言板回执。
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md)：独立验收指南，覆盖游离 `worktree` 检查、四类对抗探针（含数值守恒与收敛阶提示）、无锚定 `challenger` 架构评审、`isolated-reviewer` 隔离盲审以及 Block C `final-auditor` 端到端验收。
  - [technical-writing-guide.md](skills/swarm-teamwork/references/technical-writing-guide.md)：按需挂载于角色指南之外的外部文档与图表写作指南，覆盖读者边界隔离、可复现方法学表述、公式排版、字面化标签、简报脱敏与全新只读冷审。
- `skills/swarm-teamwork/locales/`：内置本地化技能指南包（在默认英文指南之外提供 `zh-CN` 简体中文），由 `hooks.json`（`swarm_guard.py`）在代码层透明路由。
- `skills/swarm-teamwork/scripts/pm_track.py` 与 `skills/swarm-teamwork/scripts/pm_track_lib/`：仅用 Python 3.10+ 标准库实现的 38 子命令 CLI，负责进度调度、需求影响分析、代码结构诊断、验证日志、配额冷却、进度渲染与产物归档。
- `hooks.json`：运行期 `PreToolUse` 钩子配置，由 `pm_track.py verify-hooks --use-cache` 自检，强制执行代理读写边界、未注册派生拦截、隔离评审边界、架构挑战隔离与供应商冷却期。
- 单元测试套件（`skills/swarm-teamwork/scripts/tests/`）：基于标准库 `unittest` 的模块化领域测试包（`skills/swarm-teamwork/scripts/tests/test_*.py`）。

## 工作流概览（v0.9.0）

1. **Block A（启动检查与意图对齐）**：运行 `check-schema` 与 `verify-hooks --use-cache`，调用 `sync-models` 同步实时模型，只读检查仓库与 Python 环境并确认模型路由。通过分歧具体示例澄清需求边界，执行 `init`（并发默认 `--wip-author 3`、`--wip-review 2`，设为 `0` 关闭上限；可选 `--vcs snapshot|none`、`--frozen-paths` 与 `--denied-paths` 支持非 Git 或受保护路径）、`add-req`（`must`/`optional`/`wont`）、可选 `add-milestone --user-check`（`M0` 样板里程碑）或 `--confirm-before-activate`（后续波次启动前确认）并在 Checkpoint 1 执行 `lock-request`。若存在未确认的 `--user-check` 样板里程碑，一句话核心目标先临时锁定，待用户验收 `M0` 并执行 `confirm-intent` 后转为永久锁定；否则在 Checkpoint 1 直接永久锁定。
2. **Block B（迭代多波次执行）**：使用 `apply-plan` 原子写入波次计划，并通过 `view` 查看活跃进度。默认一任务一全新代理、一波次一全新负责人，确定性角色复用校验会拦截跨任务复用评审员/挑战者、作者并发或跨无关任务复用以及波次监控代理跨里程碑残留；同时由 `validate` 汇总代理复用与上下文指标。
   - **单任务与多任务裁剪**：单任务项目跳过可选规划文档与 `final-auditor`，仅需 1 名独立 `verifier`（仅在 `--require-adversarial` 或 `bugfix`/`benchmark` 时要求对抗探针）。2 个及以上有效任务的项目在 `validate --check-completion` 前必须有至少一条通过的对抗验证记录，并在 Block C 执行独立只读 `final-auditor`。任务还可按需启用 `--review-lenses`（每个视角由不同评审员独立评审）与 `--required-metrics`（配合 `set-metric --min-target`/`--max-target` 区间阈值检查）。
   - **按依赖图控制需求变更**：核心目标永久锁定后，仅 `coordinator` 可在用户明确批准后通过 `lock-request --amend-goal` 修订（追加记录 `goal_history`），且仅 `coordinator` 可调用 `update-req`。影响 0 个已验收任务时附 `--reason` 直接生效；影响 1 个及以上已验收任务时必须传 `--confirm-rework` 并配合 `--reopen-affected`（或仅将 `must` 降级为 `optional` 且标题不变时传 `--keep-done`）。
   - **无锚定架构挑战评审**：重复打回、重开后再失败或重叠 `dead_end` 问题会自动置位 `needs_arch_challenge` 并阻断任务推进，必须由全新的只读 `challenger`（运行期钩子严格禁止其读取 `PLAN.md`、`DECISIONS.md`、`PROGRESS.md` 与 `archive/`）从第一性原理评审并由负责人记录 `resolve-challenge`。
   - **减法式代码结构诊断**：`check-code` 仅拦截反向层导入、残留临时/缓存文件与合并冲突标记，不设单文件行数硬上限；`check-code --diagnose` 输出非阻塞的仓库体量变化、最大文件清单、按体量排序的跨文件整函数重复候选、未引用符号、导入耦合、Git 变更热点与未测试目录。
   - **外部文档与冷审**：撰写论文、报告、用户指南或图表时挂载 `technical-writing-guide.md`，对任务简报脱敏并在交付前完成独立只读冷审（仅读交付物或 `<artifact_dir>/isolated/<task-id>/`，其中 `<artifact_dir>` 为单次运行产物目录，严禁接触源码、原始日志或历史记录）。
3. **Block C（终审与收尾）**：运行 `validate --check-completion` 与 `check-code --diagnose`，多任务项目运行 `final-auditor`，自底向上销毁子代理并登记 `kill-worker`，执行 `gc --archive-closed-milestones` 无损压缩并归档已关闭波次，随后运行 `model-stats`、`handoff` 并交付 Checkpoint 2。

## CLI 子命令（共 38 条）

通过 `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` 查看各子命令完整参数：

| 分组 | 子命令 |
| :--- | :--- |
| **启动与规划（7）** | `init`, `check-schema`, `verify-hooks`, `sync-models`, `apply-plan`, `lock-request`, `confirm-intent` |
| **需求与信源（3）** | `add-req`, `update-req`, `add-source` |
| **里程碑与任务（8）** | `add-milestone`, `activate-milestone`, `close-milestone`, `drop-milestone`, `add-task`, `update-task`, `cancel-task`, `set-task-status` |
| **验证与评审（7）** | `run-verify`, `record-review`, `resolve-challenge`, `complete-task`, `prepare-isolated-review`, `check-code`, `set-metric` |
| **代理与配额（5）** | `add-worker`, `switch-model`, `kill-worker`, `vendor-cooldown`, `check-quota` |
| **问题、报告与清理（8）** | `add-issue`, `close-issue`, `validate`, `render`, `handoff`, `gc`, `model-stats`, `view` |

## 安装方式

使用 Antigravity CLI 直接从 GitHub 安装：

```bash
agy plugin install https://github.com/NintendoFanboy-854/swarm-teamwork
```

或手动克隆至 Antigravity 全局插件目录：

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Antigravity 会自动发现插件、注册 `hooks.json`，并在下一轮对话启用 `/swarm-teamwork`。需安装 Python 3.10+ 与 `git`。

## 使用示例

```text
/swarm-teamwork 构建一个跨多模块的本地同步 CLI，包含完整契约测试与渐进迁移方案
```

需求已就绪时跳过交互式访谈（仍会执行 Block A 检查、模型确认与工作区只读探测）：

```text
/swarm-teamwork [skip-interview] 按 REQUEST.md 中的规格说明完成实现与验证
```

## 运行测试与插件校验

在插件根目录运行零字节码残留的单元测试套件：

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

打包或提交插件商店前使用 Antigravity CLI 校验清单与组件：

```bash
agy plugin validate --strict .
```

## 开源协议

基于 [MIT License](LICENSE) 开源。
