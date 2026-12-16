# Swarm Teamwork

[English](README.md) | 简体中文

Swarm Teamwork 是一个面向 Google Antigravity 原生多代理（`swarm`）的迭代软件工程插件，支持按项目规模在 1 至 3 层代理结构间切换：第 1 层（`coordinator` 直连叶节点代理）、第 2 层（`coordinator` 到波次负责人再到叶节点代理）以及第 3 层（`coordinator` 到 `program-lead` 再到波次负责人与叶节点代理）。

每次启动都会核验 `schema_version` 4 状态文件，通过 `verify-hooks --use-cache` 验证闭环拒绝型 `PreToolUse` 钩子，使用 `env-probe --write-python-path` 记录可用 Python 3.10+ 路径，在派生任何子代理前初始化调度状态，并同步实时模型元数据。

每个子代理只接收一份精简角色指南和显式产物读白名单。`pm_track.py` 统一管理有向任务图、需求返工范围、对抗式验证、架构挑战评审、确定性简报生成与减法式代码结构诊断。

## 定位与边界

**适用场景：**

- **中大型多模块软工与数值求解器项目**：适用于需要任务依赖调度、严格文件所有权隔离、独立对抗验收与可复现验证记录的多文件功能开发、渐进式重构以及科学计算/工业求解器代码库（支持 Python、C/C++/CUDA、Rust、Go、JavaScript/TypeScript、Fortran、Julia）。
- **按任务量自适应裁剪**：单任务项目自动跳过可选规划文档与 `final-auditor`；多任务项目按需展开至 2 层或 3 层多波次协作。
- **代码级本地化技能路由**：Antigravity 的 `PreToolUse` 钩子（`swarm_guard.py`）在 Python 代码中检测提示词语言（无语言信号时回退至系统/操作系统区域设置），并将对 `SKILL.md` 与 `references/*.md` 的整文件读取（含 `StartLine=1` 从头全读）透明重定向至 `skills/swarm-teamwork/locales/<locale>/` 下的原生译文包（默认 `en` 与 `zh-CN` 简体中文）。

**明确边界（不做什么）：**

- **不适合简单单文件小改或纯问答**：对一行修复或普通咨询拉起结构化多代理编排只会增加额外开销。
- **不是学科专属求解器或形式化证明器**：`check-code` 只强制拦截确定性结构违例（`--layer-order` 反向导入、残留临时/缓存文件、Git 合并冲突标记），其余指标均为非阻塞诊断。物理、数值或业务正确性仍由项目自身测试、基准与指标接入 `run-verify` 与 `set-metric` 验证。
- **不是完整的多语言编译器或 AST 工具链**：全部脚本仅依赖 Python 3.10+ 标准库，零第三方依赖。Python 端使用标准库 `ast`；花括号语言（C/C++/CUDA、JS/TS、Rust、Go）采用确定性注释、原始字符串与花括号扫描，不做启发式局部变量改名归一化或 `#ifdef` 宏预处理。
- **不内置托管后端或模型密钥**：运行需具备 Antigravity 原生 `swarm` 工具、Python 3.10+ 与 `git`，模型调度直接使用当前 Antigravity 会话中已可用的实时模型。

## 闭环拒绝型 `PreToolUse` 钩子启动器

`hooks.json` 注册了非可选的 `PreToolUse` 启动器（Windows 上为 `skills/swarm-teamwork/scripts/run_guard.cmd`，macOS 与 Linux 上为 `skills/swarm-teamwork/scripts/run_guard.sh`）。只要插件处于启用状态，`hooks.json` 会全局作用于所有对话。

- **Python 3.10+ 要求与自动发现**：启动器依次检查 `SWARM_TEAMWORK_PYTHON`、缓存文件 `~/.gemini/config/swarm-teamwork/python-path.txt`（自动写入或通过 `pm_track.py env-probe --write-python-path` 写入），否则在 `PATH`、系统 Python 目录、Conda/Miniforge、`uv` 与 Homebrew 中自动发现标准 Python 3.10+ 安装。
- **闭环拒绝机制**：若系统缺失 Python 3.10+、解释器路径无效或执行 `swarm_guard.py` 失败，启动器无条件以退出码 `0` 输出 `{"decision":"deny","reason":"..."}`，明确指出具体原因与修复方式。
- **解决缺少 Python 的拦截提示**：在外部终端安装 Python 3.10+，或将其可执行文件路径写入 `~/.gemini/config/swarm-teamwork/python-path.txt`，或在安装 Python 3.10+ 前先禁用 `swarm-teamwork` 插件。

## Schema v4 升级说明

`1.1.0` 版本采用 `schema_version` 4，不再向后兼容旧版（`schema_version` 1、2、3）格式的 `schedule.json`、`model-catalog.json` 与 `runtime-guards.json`。启动时运行 `pm_track.py check-schema` 列出过期文件，由 `coordinator` 干净重写为 `schema_version` 4；旧版 `runtime-guards.json` 会被忽略，并在下一次 v4 同步时自动干净重写。

## 包含内容

- [SKILL.md](skills/swarm-teamwork/SKILL.md)：`/swarm-teamwork` 精简主控协调指南（声明 `disable-model-invocation: true`，仅显式触发），涵盖角色路由、优先级立场、单任务与多任务裁剪、四级外部信源、Block A 启动与意图澄清、Block B 滚动波次执行、需求与现实冲突上报以及 Block C 终审收尾。
- 5 份精简参考指南（位于 `skills/swarm-teamwork/references/`，包含 4 份角色指南与 1 份按需加载的外部技术写作与冷审指南）：
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md)：Block A 模型选择（`sync-models` 与推理档位匹配）与只读 `explorer` 环境探测（`env-probe`）。
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md)：波次负责人指南，覆盖 `view`、无重叠任务拆解、确定性简报生成（`apply-plan --write-briefs` / `write-brief`）、评审路由、`resolve-challenge`、`check-code --diagnose`、`close-milestone --close-wave` 与配额恢复。
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md)：实现角色指南，覆盖证据纪律、完整性模式、减法编码、`[blocked]` 升级条件、二进制补丁导出与简短回执。
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md)：按角色分段的独立验收指南（`critic`、带游离 `worktree` 与四类对抗探针的 `verifier`/`sec-auditor`、无锚定 `challenger`、`isolated-reviewer` 与 Block C `final-auditor`）。
  - [technical-writing-guide.md](skills/swarm-teamwork/references/technical-writing-guide.md)：按需挂载于角色指南之外的外部文档与图表写作指南，覆盖读者边界隔离、可复现方法学表述、公式排版、字面化标签、简报脱敏与全新只读冷审。
- `skills/swarm-teamwork/locales/`：6 份技能指南的原生 `zh-CN` 简体中文镜像，由 `swarm_guard.py` 在代码层透明路由。
- `skills/swarm-teamwork/scripts/pm_track.py` 与 `skills/swarm-teamwork/scripts/pm_track_lib/`：仅依赖 Python 3.10+ 标准库的 40 子命令 CLI，覆盖调度状态、环境探测、简报生成、需求影响分析、代码结构诊断、验证日志、配额冷却、原子波次收尾、进度渲染与产物归档。
- `hooks.json`、`run_guard.cmd`、`run_guard.sh` 与 `swarm_guard.py`：闭环拒绝型 `PreToolUse` 启动器与边界守护，由 `pm_track.py verify-hooks --use-cache` 自检。
- 单元测试套件（`skills/swarm-teamwork/scripts/tests/`）：基于标准库 `unittest` 的模块化领域测试包（`skills/swarm-teamwork/scripts/tests/test_*.py`）。

## 工作流概览（v1.1.0）

1. **Block A（启动检查与意图澄清）**：通过闭环拒绝型启动器确认 Python 3.10+ 可用。在派生任何 Block A `explorer` 或 `critic` 前，依次运行 `check-schema`、`verify-hooks --use-cache`、`env-probe --write-python-path` 与 `pm_track.py init`。
   - **模型与环境探测**：调用 `swarm{action:"models", all:true}` 与 `sync-models`，只读探测仓库（按需派生已注册 `explorer`），并将模型与推理档位确认推迟至 Checkpoint 1。
   - **意图澄清与 Checkpoint 1**：顶层 `coordinator` 逐题开展决策树访谈（仅 `[skip-interview]` 跳过），多任务项目派生只读 `critic`；若探测暴露前提与现实冲突则直接汇报证据而不锁定目标；通过 `add-req` 登记至少 1 条活跃 `must` 及可选 `M0`/`--confirm-before-activate`，在 Checkpoint 1 一并确认模型/档位与范围并暂停，销毁 Block A 代理后执行 `lock-request`（`confirm-intent` 转正 `M0`）。
2. **Block B（滚动波次迭代执行）**：将计划视为可修订假设（仅细化当前活跃波次，并在任务阻塞与波次关闭时输出滚动波次即时提示以修订、裁剪或重开）。先通过 `add-worker --task <tid>`（或 `apply-plan` 中的 `workers` 数组）注册代理，再生成简报（`apply-plan --write-briefs` / `write-brief`），随后将 `board_pointer` 传入 `swarm{action:"add"}` 派生代理，并通过 `view` 查看活跃状态。
   - **单任务与多任务裁剪**：单任务项目跳过可选规划文档与 `final-auditor`；2 个及以上有效任务的项目须通过至少一条对抗验证并在 Block C 运行独立 `final-auditor`。任务支持 `--review-lenses`、`--require-adversarial`、`--require-cold-review`、`--required-metrics`（配合 `set-metric --min`/`--max` 阈值检查）与 `--resource-lock`（配合 `run-verify` 串行化重算力任务）。
   - **需求变更与架构挑战**：核心目标锁定后，仅 `coordinator` 可执行 `lock-request --amend-goal`、`update-req` 或 `update-task --clear-user-decision`。重复打回、重开后再失败、重叠 `dead_end` 问题或任务阻塞冲突均会触发全新只读 `challenger` 评审与三路 `resolve-challenge --decision <continue|replan|escalate-user>`。
   - **需求与现实冲突硬锁（`escalate-user`）**：当 `challenger` 实测复现需求与仓库/运行环境（或 `frozen_paths`/`wont`）冲突时，`resolve-challenge --decision escalate-user --review-file <path>` 会置位 `awaiting_user_decision` 硬锁，拦截绕过修改与任务完成，直至 `coordinator` 落实用户决策。
   - **减法式诊断与冷审**：`check-code` 仅拦截反向层导入、残留临时/缓存文件与合并冲突标记；`check-code --diagnose` 在本地与远端 `--ssh-host` 均输出完整的非阻塞结构与 AST 诊断。外部交付物挂载 `technical-writing-guide.md`，派发前脱敏简报，并在完成前通过全新只读冷审。
   - **原子波次收尾**：完成 `complete-task` 后自底向上销毁波次代理与 `monitor-m{N}`、登记 `kill-worker`，运行 `close-milestone --id <mid> --seq <seq> --close-wave` 一次性完成校验、关闭波次、归档压缩、合并 `model-stats` 并生成含 DAG 对话成本与返工统计的 `HANDOFF.md` 与 `PROGRESS.md`，随后完成复核。
3. **Block C（终审与交付）**：多任务项目运行 `final-auditor`，外部交付物确认已通过冷审。局部缺陷在 Block C 修复，结构性缺陷重开 Block B。自底向上销毁剩余代理、登记 `kill-worker`，执行 `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`，随后交付 Checkpoint 2。

## CLI 子命令（共 40 条）

通过 `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` 查看各子命令完整参数：

| 分组 | 子命令 |
| :--- | :--- |
| **启动与规划（9）** | `init`, `check-schema`, `verify-hooks`, `env-probe`, `sync-models`, `write-brief`, `apply-plan`, `lock-request`, `confirm-intent` |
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

需求已就绪时跳过交互式访谈（仍会执行 Block A 检查、模型确认与只读仓库探测）：

```text
/swarm-teamwork [skip-interview] 按 REQUEST.md 中的规格说明完成实现与验证
```

## 测试与插件校验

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
