---
name: praxismesh
description: 当用户要持久组织任务、角色接管或共享知识时接入 PraxisMesh；普通任务无需治理。
---

# PraxisMesh 接入路由

仅在用户明确要**持久组织任务、角色接管或共享知识**时使用本技能。普通一次性任务不要求接入治理。

## 可靠起步

先查看实例状态；确认当前目录是用户选择的项目后，再登记工作区；需要组织语义时先看组织命令帮助：

```bash
{{command}} status
{{command}} runtimes --installed
{{command}} workspace list
{{command}} organization --help
```

复用已有 Workspace；仅在用户选择的新项目根执行 `{{command}} workspace attach . --kind persistent`。使用返回的 ID 查看 `map show WORKSPACE_ID` 和 `task list WORKSPACE_ID`，没有地图时可用 `map scan WORKSPACE_ID` 进行本地分析。以上子命令都使用同一实例前缀 `{{command}}`。需要项目说明时先预览 `workspace onboard WORKSPACE_ID`，获准后才加 `--apply`。需要只读 MCP 时使用 `mcp --workspace-id WORKSPACE_ID`；不要自行启用执行或写入客户端配置。

任务、任职、认领或记忆操作都必须先读取对应命令的 `--help`，只使用当前 CLI 实际列出的参数；不要猜参数或把一次执行当成持久任职。`Agent` 是执行实体，`Role` 是持续职责；身份本身不是权限。需要进一步操作时，保留原生审批，并把未知结果如实保留为未知。

## Orchestra 组织角色工作流

主 Agent 仍是 Super。任意组织角色先用现有生命周期入口认领；`--model` 填实际的 Super 目标 ID，而不是模型名称：

```bash
praxismesh org lifecycle start /path/to/project orchestra --model <SUPER_TARGET_ID>
```

认领后，Super 负责调查与规划：明确接口、关键算法、易错边界和验收方式；先用反例核对易错逻辑，给每个独立交付物一个稳定 key、必要接口、已有失败证据，以及带预期结果的最小行为用例。

具体实现与修复全部由 Sub 完成，Super 不亲自写任何实现（哪怕一行）；不确定或高风险事项由 Sub 做必要的局部行为检查，优先复用现成命令。若已定位为低风险小改，且 Super 能立即独立执行同一检查、没有额外必需的自检要求，可在派工时明确由 Super 集中检查；Sub 必须明报未测，且不降低验收门槛。

已定位时给出文件、符号、关键类型和修改范围，避免 Sub 重复搜索。Super 对真实合并结果独立回归并验收边界，新增验收先用反例证伪，不以编译或进程成功代替验收。Sub 不递归、不再派工。`--sub` 省略时走 canonical Sub；调用新版 Orchestra 插件的专用入口时用 `--sub-only`，避免插件回落到 Super。失败只能修复或替换失败叶子，不能把失败切成 Super，也不要重放已使用的 key。

- 共享上下文且可沿同一短链路验收的单个交付物：默认交给同一 Sub，连同实现和对应回归测试整包交付；用多个 `--accept` 分别验收；Super 保留独立反例、核对测试预期并做终验。
- 接口稳定、文件独占且可独立验证的模块：即使属于同一目标也按模块并行；不要横拆实现／测试，也不要按总文件数硬合。

互不依赖的叶子用 `dispatch-batch` 同轮并行，等整批返回再集成，不轮询或重复探索。同一父 Execution 的不同叶子可以并行：`dispatch-batch` 用独立连接同时启动并按输入顺序返回各自真实终态（任一未成功则退出码 2），HTTP 为 `POST /api/executions/{id}/dispatch-batch`（`execute: true`），MCP 为执行模式下的 `execution_dispatch_batch`。单个 `dispatch` 也可用 `--file`/`--heavy` 声明范围。在途叶子至多 4 个，声明的独占 files 不得重叠，heavy 同时至多一个；违反时整批在启动前被拒绝，不排队、不重试、不自动验收。files 是协作约定，不是 OS 沙箱。

```bash
# 叶子只在明确 --execute 时派发；每个 --accept/--constraint 可重复
praxismesh org execution dispatch EXECUTION_ID TOKEN \
  --key leaf-research --goal '调查现有入口' \
  --accept '给出可复现结论' --accept '不修改源码' \
  --context '只读调查' --constraint '禁止实现' --sub <SUB_TARGET_ID> --execute

# 独立叶子同轮并行（1–4 个）：每项 key/goal/acceptance，可选独占 files（省略即只读）与 heavy。
cat > jobs.json <<'JSON'
[{"key": "leaf-read", "goal": "调查入口", "acceptance": ["结论可复现"]},
 {"key": "leaf-fix", "goal": "修复解析", "acceptance": ["定向测试通过"], "files": ["pkg/parse.py"], "heavy": true}]
JSON
praxismesh org execution dispatch-batch EXECUTION_ID TOKEN --jobs jobs.json --execute

# 查看父 Execution 下的叶子；失败时保留真实状态
praxismesh org execution subtasks EXECUTION_ID TOKEN

# 失败叶子用新 key 显式替代，不重放原 key
praxismesh org execution dispatch EXECUTION_ID TOKEN \
  --key leaf-research-retry --goal '补充调查' \
  --accept '证据完整' --replaces leaf-research --execute

# Super 按实际证据逐项验收，全部完成后才结束父 Execution
praxismesh org execution accept-sub EXECUTION_ID TOKEN \
  --key leaf-research --evidence ./evidence.json
praxismesh org execution finish EXECUTION_ID TOKEN done --evidence ./parent-evidence.json
```

这些命令只服务于组织执行；非组织框架继续使用其原有入口，不把 Sub 派工混入普通任务或模型配置。

## 会话接入边界

默认技能部署不注册 Hook。仅显式安装了 Claude Code SessionStart 接入时，客户端才会调用：

```bash
{{command}} hook --client claude-code
```

它读取客户端原生 stdin 中的 `cwd` 并登记 Workspace，不声称 Agent 已任职、任务已完成或事件已经触发。技能接入不会自动付费、重放、审批或设置 Stop 门禁，也不复制 transcript、凭据或项目设置；不需要时不要主动启用治理。

接入、升级和卸载先运行 `{{command}} integration --help`，再使用只读 `plan`／`status` 检查明确选择的客户端根目录；只有显式 `--apply` 才写配置。普通平台安装不等于安装客户端集成，不能静默覆盖已有接入。
