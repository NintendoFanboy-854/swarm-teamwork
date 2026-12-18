# Swarm Teamwork

[English](README.md) | 简体中文

Swarm Teamwork 是一个面向 Google Antigravity 原生多代理（`swarm`）的迭代软件工程与科研计算编排插件，支持按项目规模在 1 至 3 层代理结构间切换：第 1 层（`coordinator` 直连叶节点代理）、第 2 层（`coordinator` 到波次负责人再到叶节点代理）以及第 3 层（`coordinator` 到 `program-lead` 再到波次负责人与叶节点代理）。

`2.1.3` 版本采用 `schema_version` 5，将 CLI 全面收敛为 7 条生命周期事务命令（`probe`、`plan`、`spawn`、`verify`、`gate`、`close-wave`、`view`），将 `PreToolUse` 收缩为极简顶层主控启动门禁，并将子代理读写隔离与盲审边界全部下沉至提交门禁与波次关闭门禁的双地面真值核验：宿主分块日志 `tool_calls` 审计，以及带跨全模式常驻 `frozen_paths` `SHA-256` 基线的磁盘/Git 核验。

## 定位与边界

**适用场景：**

- **中大型多模块软工与数值求解器项目**：适用于需要任务依赖图调度、无重叠文件所有权、多波次人工审阅停顿与可复现验证记录的多文件功能开发、渐进式重构以及科学计算/工业求解器代码库（支持 Python、C/C++/CUDA、Rust、Go、JavaScript/TypeScript、Fortran、Julia）。
- **大型非 Git 数据工作区（`vcs: "fs"` 与 `code_roots`）**：将受控源码、测试与文稿目录（`code_roots`）与外部大型模拟数据目录彻底解耦，采用 `(size, mtime_ns)` 一级元数据索引（未改动文件零字节读取）；大型模拟数据目录对 `verifier` 保持可读，同时在 `git`、`fs`、`none` 全部模式下独立强制执行 `frozen_paths` `SHA-256` 防篡改基线。
- **按任务量自适应裁剪**：单任务项目自动跳过可选规划文档与 `final-auditor`；多任务项目按需展开至 2 层或 3 层多波次协作，并支持可选的人工停顿门禁（`user_check` 与 `confirm_before_activate`）。
- **引用透明本地化**：在初始化阶段（`plan` 或 `probe`）确定 `locale: "en"` 或 `"zh-CN"`，由 `probe` 与 `spawn` 直接输出 `skills/swarm-teamwork/references/` 或 `skills/swarm-teamwork/locales/zh-CN/references/` 下目标语种指南的字面路径，不再在 `PreToolUse` 中静默改写 `read_file` 路径。

**明确边界（不做什么）：**

- **不适合简单单文件小改或纯问答**：对一行修复或普通咨询拉起结构化多代理编排只会增加额外开销。
- **不是内核态进程沙箱**：Antigravity 原生 `swarm` 子代理不派发插件 `PreToolUse` 钩子。`PreToolUse` 仅负责顶层主控启动门禁、Checkpoint 1 写锁（在初始范围与模型确认加锁前阻断仓库文件写入）、代理预注册、看板简报预算与厂商冷却拦截；子代理的工具调用与读写隔离由 `gate` 与 `close-wave` 阶段直接读取宿主 `members.json` 与 `chunks/transcript_full`（或 `chunks/transcript`）日志并叠加磁盘与 `frozen_paths` 差异强制审计。
- **不是学科专属求解器或形式化证明器**：`verify --check-code` 仅拦截确定性结构违例（`--layer-order` 反向导入、残留临时/缓存文件、合并冲突标记）并报告 AST 重复块与未引用符号；领域正确性由项目自身测试、对抗探针与登记在 `plan` 中的指标边界经 `verify` 验证。
- **不内置托管后端或模型密钥**：全部脚本仅依赖 Python 3.10+ 标准库，零第三方依赖；模型路由直接使用当前 Antigravity 会话中已可用的实时模型。

## 闭环拒绝型顶层 `PreToolUse` 启动器

`hooks.json` 注册了极简 `PreToolUse` 启动器（Windows 上为 `skills/swarm-teamwork/scripts/run_guard.cmd`，macOS 与 Linux 上为 `skills/swarm-teamwork/scripts/run_guard.sh`），仅挂载顶层主控派生与写文件工具（`swarm`、`invoke_subagent` 与文件写入工具）。所有只读、搜索、看板、MCP 与命令行工具均零钩子进程冷启动开销。

- **Python 3.10+ 自动发现**：依次检查 `SWARM_TEAMWORK_PYTHON`、`~/.gemini/config/swarm-teamwork/python-path.txt`（由 `pm_track.py probe --write-python-path` 写入），随后扫描系统、`Conda`/`Miniforge`、`uv` 与 `Homebrew` 标准安装路径。
- **闭环拒绝机制**：若系统缺失 Python 3.10+ 或 `swarm_guard.py` 执行失败，启动器以退出码 `0` 输出 `{"decision":"deny","reason":"..."}` 并给出精确修复指引。
- **零影子代理副本**：`runtime-guards.json`（`schema_version` 5）仅保存活跃 `schedule.json` 路径指针，`swarm_guard.py` 直接读取活跃 `schedule.json`。

## Schema v5 升级说明

`2.1.3` 版本采用 `schema_version` 5，不保留对 `schema_version` 4 及更早版本状态文件（`schedule.json`、`model-catalog.json`、`runtime-guards.json`）的向后兼容层。新项目请通过 `pm_track.py plan --json <init_json>` 干净初始化，并通过 `pm_track.py probe --check-schema` 校验。

## 包含内容

- [SKILL.md](skills/swarm-teamwork/SKILL.md)：精简主控协调协议（`disable-model-invocation: true`，仅显式 `/swarm-teamwork` 触发），覆盖强制边界、闭合 12 角色路由、Block A 单跳意图访谈、Block B 滚动波次、需求与现实冲突升级以及 Block C 终审收尾。
- 6 份严格 1:1 对齐的中英文参考指南，分别位于 `skills/swarm-teamwork/references/`（`en`）与 `skills/swarm-teamwork/locales/zh-CN/references/`（`zh-CN`）：
  - [setup-models-and-env.md](skills/swarm-teamwork/locales/zh-CN/references/setup-models-and-env.md)：Block A 模型目录同步（`probe --sync-models`）与不隐式调用 `git` 的只读 `explorer` 环境探测。
  - [lead-guide.md](skills/swarm-teamwork/locales/zh-CN/references/lead-guide.md)：波次负责人指南，覆盖 `view`、声明式 `plan` 变更、原子 `spawn`、分片物理真值审计、`gate`、`close-wave` 与厂商配额冷却调度。
  - [implementer-guide.md](skills/swarm-teamwork/locales/zh-CN/references/implementer-guide.md)：实现者指南（`implementer`、`fixer`、`test-author`），覆盖证据纪律、`code_roots` 与 `files` 作用域、`frozen_paths`、宿主 `[quota]` 禁自切模规则与非空洞测试日志。
  - [verifier-guide.md](skills/swarm-teamwork/locales/zh-CN/references/verifier-guide.md)：按角色分段的独立验证指南（`critic`、带原始场异常核查纪律与四类对抗探针的 `verifier`/`sec-auditor`、无锚定 `challenger`、支持 `.mp4` PNG 关键帧拼图的两阶段 `isolated-reviewer` 以及 Block C `final-auditor`）。
  - [monitor-guide.md](skills/swarm-teamwork/locales/zh-CN/references/monitor-guide.md)：配合内置 `swarm_monitor` 的独立监控员指南，严格禁止 `run_command`、写文件、读仓库与自行 `swarm{action:"model"}`，并遵守简报中注入的活跃 `vendor_cooldowns`。
  - [technical-writing-guide.md](skills/swarm-teamwork/locales/zh-CN/references/technical-writing-guide.md)：按需挂载于角色指南之外的外部论文、报告、图表、表格与用户指南写作规范，覆盖读者边界、可复现方法学、公式、字面化标签与全新两阶段冷审。
- `skills/swarm-teamwork/scripts/pm_track.py` 与 `skills/swarm-teamwork/scripts/pm_track_lib/`：仅依赖 Python 3.10+ 标准库的 7 命令生命周期 CLI，底层共享闭合 12 角色 `ROLE_SPECS` 字典、分块宿主日志审计器、`code_roots`/`frozen_paths` 引擎、AST/花括号代码扫描器与 DAG 成本遥测模块。
- `hooks.json`、`run_guard.cmd`、`run_guard.sh` 与 `swarm_guard.py`：极简闭环拒绝型顶层 `PreToolUse` 启动门禁，由 `pm_track.py probe --verify-hooks` 自检。
- 单元测试套件（`skills/swarm-teamwork/scripts/tests/`）：基于标准库 `unittest` 的模块化测试集，覆盖全部 7 条命令、钩子探针、脱敏真实宿主分块日志回放评测、`code_roots`/`frozen_paths` 与本地部署工具。

## CLI 命令（7 条生命周期事务）

运行 `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` 查看完整参数：

| 命令 | 核心职责 |
| :--- | :--- |
| `probe` | 默认零副作用的环境探测、Python 路径缓存（`--write-python-path`）、顶层钩子自检（`--verify-hooks`）、schema v5 校验（`--check-schema`）及模型目录与配额同步（`--sync-models`、`--check-quota`）。除非显式指定 `--vcs git`，绝不调用 `git`。 |
| `plan` | 单一原子声明式 JSON 事务（`--json`），统一完成初始化（`init`）、可选 `baseline_cmd` 与运行期 `wip_limits`、信源、指标边界、需求增改删（含因果 DAG 返工影响分析与 `--dry-run`）、里程碑（`user_check`、`confirm_before_activate`、`confirm_intent`）、`lock_request`（含带授权用户消息序号 `user_seq` 审计的 `amend_goal`）、任务、问题与 `vendor_cooldowns`。 |
| `spawn` | 原子完成代理注册（`--tier` 由 `--parent` 确定性推导）、角色复用与厂商冷却校验、`isolated-reviewer` 匿名交付物暂存（含视觉与 `.mp4` 关键帧拼图校验）、本地化简报生成与单行 `board_pointer` 输出，以及 `--switch-model`、批量 `--kill` 与零贡献中止代理的 `--kill --discard --reason` 审计登记。 |
| `verify` | 执行或登记任务测试、已登记基线命令（`--baseline`，支持独立或任务级执行）与对抗探针，支持主机级 `--resource-lock` 重算力互斥锁、空洞零用例输出拦截、指标边界核验、`code_roots`/`frozen_paths`/Git 文件核验（`--check-files`），以及独立或任务级 `--check-code [--diagnose]` AST 诊断（支持本地与 `--ssh-host` 流式扫描）。 |
| `gate` | 双地面真值提交门禁：按 `ROLE_SPECS` 审计代理宿主日志，并核验 `code_roots`/Git 作用域（`--check-files`）与常驻 `frozen_paths` `SHA-256`；记录多视角评审、裁决架构挑战（`continue`、`replan`、`escalate-user`）并原子完成任务结项（`--complete`）。 |
| `close-wave` | 强制校验波次代理与 `monitor` 已销毁轮换，审计波次代理宿主日志（含 `--discard` 代理的闭环替代校验）并复核 `frozen_paths`，回填 DAG 成本（`pass0`、`local_rework`、`escaped_rework`）与 `model-catalog.json` 经验统计，对照已存基线报告结构熵检查结果，将已关波次归档压缩至 `archive/<milestone>/schedule_slice.json`，支持最终完工核验（`--check-completion`），并生成 `HANDOFF.md` 与 `PROGRESS.md`。 |
| `view` | 渐进式只读查询（`--active`、`--all`、`--milestone`、`--task`），输出 `ready_tasks` 与拓扑 `parallel_layers`、模型经验统计（`--stats`）以及全量不变量核验（`--validate [--check-completion]`）。 |

## 安装方式

使用 Antigravity CLI 直接从 GitHub 安装：

```bash
agy plugin install https://github.com/NintendoFanboy-854/swarm-teamwork
```

或手动克隆至 Antigravity 全局插件目录：

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

需安装 Python 3.10+；仅使用 `vcs: "git"` 模式时需要安装 `git`。

## 使用示例

```text
/swarm-teamwork 构建一个跨多模块的本地同步 CLI，包含完整契约测试与渐进迁移方案
```

需求已就绪时跳过交互式访谈（仍会执行 Block A 探测、模型确认与只读仓库检查）：

```text
/swarm-teamwork [skip-interview] 按 REQUEST.md 中的规格说明完成实现与验证
```

## 测试与插件校验

在插件根目录运行零字节码残留的单元测试套件：

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts/tests -p "test_*.py" -t skills/swarm-teamwork/scripts -v
```

打包或提交插件商店前使用 Antigravity CLI 校验清单与组件：

```bash
agy plugin validate --strict .
```

## 开源协议

基于 [MIT License](LICENSE) 开源。
