# 架构与移植指南（ARCHITECTURE）

面向**后来者**：读这一篇就能知道「代码怎么分层、数据怎么流、要改哪里、怎么搬走」。
配套文档：[启动协议规范](PROTOCOL.md)、[扩展路线](EXTENSIONS.md)。

---

## 1. 分层（依赖方向严格单向）

```
        ┌─────────────────────────────┐
        │  src/fast_ros2_launch/app.py │  进程入口：库自愈 → QApplication → 主窗
        └──────────────┬──────────────┘
                       │
        ┌──────────────▼──────────────┐
        │  gui/   (PyQt6 层)          │  只做「呈现 + 交互」，不含业务规则
        │  main_window / workspace_tree│
        │  arg_form / run_panel        │
        │  themes / workers            │
        └──────────────┬──────────────┘
                       │  只允许 gui → core
        ┌──────────────▼──────────────┐
        │  core/  (纯逻辑，无 Qt)      │  可被任何前端复用（Web/TUI/CLI）
        │  workspace / proc / env      │
        │  launch_args / launch_cmd    │
        │  launch_parser / discovery   │
        │  workspace_registry          │
        └─────────────────────────────┘
```

**硬规则**
- `core/` **禁止** `import PyQt6`（可以用 grep 校验：`grep -rn "PyQt6" src/fast_ros2_launch/core/` 必须为空）。
- `gui/` 不直接做文件扫描、不发子进程，全部经 `core/` + `Worker`。
  **已知例外**：`_sub_ws_suggestions` 在 GUI 线程做**一层**目录枚举 + `is_workspace_root`（已限定深度，开销很小）；`_load_workspaces` 用 `is_dir()` 过滤已失效目录。
- `core/` 内模块之间可以有依赖，但**不得**反向依赖 `gui/`。

## 2. 模块职责一览

| 模块 | 职责 | 关键 API |
|---|---|---|
| `app.py` | 进程入口：库自愈 → QApplication → 主题 → 主窗 | `main()` |
| `log.py` | 双通道日志（落盘 `app.log` + stderr） | `get_logger` / `log_dir` |
| `core/atomic.py` | 同目录临时文件、权限、fsync、可选冲突检查 | `atomic_text` |
| `core/development.py` | 限定工作区内的文本读写与可取消构建，依赖 atomic / workspace / env / proc | `Document`、`build_command`、`Build.run` |
| `core/ros_tools.py` | 独立 ProcessManager 管理外部命令和停止，复用 env 快照 | `tool_env`、`RosTool` |
| `gui/native_tools.py` | 管理菜单、页签、重连和关闭，X11 下接收 XID | `NativeTabs` |
| `gui/rqt_host.py` | 由系统 Python 直接执行，以 Qt5 加载 rqt 插件并报告 XID | `_main` |
| `core/monitor.py` | 取协议环境或调用 env，独立进程读写 JSON 行，保留最近帧 | `Monitor.run` |
| `core/graph_probe.py` | 宿主 ROS Python 下发现端点并采样一个话题，延迟导入 ROS | `graph_snapshot`、`service_snapshot` |
| `gui/dev_tools.py` | 选择子工作区，协调编辑窗口与协议 env_ready 事件 | `DevTools` |
| `gui/editor.py` | 单文件编辑、查找、冲突提示，Worker 构建，成功通知主窗 | `Editor.open_file`、`built` |
| `gui/monitor.py` | 接收最新图，端点过滤与采样控制 | `MonitorWindow.connect_graph` |
| `gui/protocol_widgets.py` | 协议专用表格、步骤列表、变量对话框及字段校验 | 由 ProtocolPanel 组合 |
| `core/workspace.py` | 扫描工作区（源码包 / 已安装包 / launch / 可执行） | `scan_workspace(root, *, with_installed, max_src_depth) -> WorkspaceScan` |
| `core/workspace_registry.py` | 工作区列表持久化 + 显示名去重 | `load_workspaces` / `save_workspaces` / `display_labels` |
| `core/launch_args.py` | launch 参数模型与表单值 → argv 片段 | `LaunchArg` / `build_launch_argv(dict) -> list[str]`（argv 语义）/ `format_launch_value(str)`（shell 语义）/ `infer_type_from_default` / `launch_arg_from_declare` |
| `core/launch_cmd.py` | `ros2 launch` / `ros2 run` **整条命令**构造 | `build_launch_argv(*, pkg, launch_path, relpath, source, args)` / `build_run_argv(*, pkg, executable, args)`（参数走 `--ros-args -p`） / `launch_label` / `args_to_argv` |
| `core/launch_parser.py` | 独立进程加载 launch 描述，超时或失败允许手动输入 | `parse_launch_file_args(launch_file)` → `LaunchArgsResult` |
| `core/env.py` | 环境快照（source setup.bash 后取 env；distro 优先级） | `snapshot_env` / `source_env_for_ws` / `detect_distro_setups` / `workspace_setup_path` / `EnvSnapshotError` |
| `core/proc.py` | 进程注册表、分级停止（SIGINT→TERM→KILL）、输出缓冲 | `ProcessManager` / `ProcessHandle` |
| `core/discovery.py` | 判断/发现 colcon 工作区根（备用） | `is_workspace_root` / `discover_workspaces` |
| **`core/template.py`** | 协议模板渲染（`${var}`、`${env:NAME:-default}`、`${pkg_share:…}`、`$$`）、run_id / 空闲 ROS_DOMAIN_ID 生成 | `render` / `find_tokens` / `stringify` / `generate_run_id` / `free_ros_domain_id` |
| **`core/protocol.py`** | `fast_ros2_launch.json` 模型/加载/校验/发现/原子保存/变量求值 | `load_protocol` / `save_protocol` / `discover_protocols` / `load_for_workspace` / `resolve_values` / `Protocol` / `Step` / `Variable` |
| **`core/planner.py`** | 环境快照计划 + 步骤命令计划（launch/run/exec/write、pkg 前缀解析） | `setup_paths` / `Planner` / `Ros2PkgResolver` / `StepPlan` |
| **`core/runner.py`** | 协议会话：按序启动 → 就绪检查 → 运行段监控 → 取消/失败逆序停止；事件流 | `LaunchSession` / `RunnerEvent` / `SessionResult` / `Ros2ReadyProbe` |
| `gui/main_window.py` | 三栏布局、状态编排、把 core 接到控件上；协议自动加载/会话接线 | `MainWindow` |
| `gui/workspace_tree.py` | 包树渲染与过滤（无业务状态） | `populate_tree` / `apply_text_filter` / `render_empty_workspace` / `render_no_workspace` |
| `gui/arg_form.py` | 参数表单（类型推断控件 + 自由输入） | `ArgForm.set_args/collect` |
| **`gui/protocol_panel.py`** | 启动协议面板：三 tab（启动序列/参数/环境）、拖拽重排、单步参数编辑、变量/预设、保存 | `ProtocolPanel.set_context/prepare_start/save/add_step_from_current`；信号 `start_requested` / `stop_requested` / `add_current_requested` / `saved` |
| **`gui/protocol_worker.py`** | 协议会话 QThread（把 `LaunchSession.run` 放后台，事件经 Qt 信号回 GUI） | `ProtocolWorker.event` / `cancel()` |
| `gui/run_panel.py` | 运行进程表、状态机、内嵌输出视图；「全部停止」可被协议会话接管 | `RunPanel.register/stop_one/clear_row/uid_at_row/select_row/log_tail/shutdown/stop_polling/set_stop_hook/mark_stopping`；信号 `log_ready` |
| `gui/themes.py` | 亮/暗双主题 QSS（全部走 token） | `apply_theme` / `build_qss` / `TOKENS` / `current_tokens` |
| `gui/workers.py` | QThread 封装：把阻塞调用挪出 GUI 线程 | `Worker(fn, *args, **kwargs)`（`tag` 传上下文）/ `retire()`；信号 `done/failed/finished_any`；**捕 BaseException** |

### 远程模块（v2.4）

| 模块 | 职责 | 对外接口 |
|---|---|---|
| remote/client.py、web/{index.html,screen.css,screen.js,workspace.js,tools.js} | aiohttp 回环入口、凭据校验、浏览器交互和本机绘图 | fast-ros2-remote |
| remote/transport.py | OpenSSH argv 构造、握手、限时等待和子进程回收 | ssh_command、tunnel、command |
| remote/profiles.py | 连接设置校验、单个自动连接目标、原子替换 | Profiles |
| remote/host_files.py | 远端登录用户的目录、限额传输与冲突检查 | execute |
| remote/host_terminal.py | PTY 登录 shell、窗口尺寸、信号 | SSH 标准流 |
| remote/host_service.py | 安装、校验、启停、卸载与私有套接字转发 | manage、relay |
| remote/payload.py、agent.py | 压缩 core 源码、临时目录内按 JSON 行调用原有扫描、协议、进程、编辑和监控模块 | payload、Agent |
| scripts/frl-session.py | SSH 标准流桥接，flock 保证单实例，启动和回收 X11、窗口管理器与原 GUI | Linux 完整模式 |
| scripts/prepare-remote.py、remote-client.py、build-windows.cmd | 校验 noVNC 和 xterm.js、Windows 启动入口与打包 | PyInstaller |

轻量与托管连接共用代理和界面。托管连接由 systemd 为每个 SSH 转发启动一个代理，轻量连接临时传送代理。两者在主控机绘制，目标脚本仅依赖 core 与标准库，ROS 探针在独立进程加载。完整模式使用 noVNC 和独立显示，直接复用原 GUI。core 不依赖 Qt、HTTP 或 SSH。连接和生命周期详见 [远程调试](REMOTE.md)。

## 3. 一次「启动」的数据流

```
用户点包 → 左树 itemClicked
        → MainWindow._on_pkg_clicked      （清表单、填中部列表）
用户点 launch → 列表 itemClicked
        → _on_item_clicked               （立刻 clear_selection，防串台）
        → Worker(parse_launch_file_args) → _on_args_parsed → ArgForm.set_args
用户点「启动」→ _launch
        → 校验：_args_source 必须对应当前 launch（防旧参数串台）
        → 校验：同 label 未在运行、未重复点击
        → core.launch_cmd.build_launch_argv(...)   （GUI 里 import 别名为 build_launch_command）
        → Worker(_make_env)              （core/env：source ROS + 工作区）
        → _do_start → ProcessManager.start（core/proc）
        → RunPanel.register → 1s 轮询刷新状态/输出
用户点「停止」→ RunPanel.stop_one → Worker(ProcessManager.stop)（分级杀进程树）
        → 轮询发现进程已退出 → 状态「● 已停」+ 按钮变「清除」
```

**要点**：所有耗时操作（扫描 / 解析 / 环境快照 / 停止）都在 `Worker` 里；GUI 线程只做
控件更新。读取进程输出必须用 `os.read(fd)`（非阻塞），见进程管理约定。

### 3.1 一次「协议启动」的数据流（V2）

```
工作区扫描完成 → _on_scan_done
        → Worker(load_for_workspace)            （发现 fast_ros2_launch.json + 校验）
        → _on_protocol_loaded → ProtocolPanel.set_context（自动切到「启动协议」tab）
用户点「▶ 启动全部」
        → ProtocolPanel.prepare_start()         （flush 编辑 + validate_protocol + values/disabled）
        → LaunchSession(protocol, manager=ProcessManager, ...) + ProtocolWorker(QThread)
        → runner.run()：
             resolve_values → setup_paths → snapshot_env（可取消）
             → Ros2PkgResolver → Planner → 先 plan 完所有启用步骤
             → 逐步：pm.start / write（原子）→ settle → ready 探针 → 下一步
             → 运行段监控（0.25 s）：必需步 exit 0→finished；非 0→failed；取消→cancelled
             → 逆序 manager.stop_many(...)（SIGINT→SIGTERM→SIGKILL，整批分阶段）
        → RunnerEvent 经 ProtocolWorker.event 投递 GUI：
             step running → RunPanel.register/select_row；ProtocolPanel.mark_step
用户点「停止全部」（RunPanel）或协议面板「停止」
        → panel stop → session.request_stop()（只置 Event）
        → RunPanel 全部停止先走 set_stop_hook（会话活跃时接管，防止下一步继续启动）
        → runner 运行段/启动段检测 Event → 逆序 stop_many → SessionResult(cancelled)
```

**协议关键约束**：协议文件是纯数据；自动加载不执行任何命令；所有命令 argv 列表（`shell=False`）；
未知字段保留；保存用同目录 tmp + `os.replace`；`${pkg_share}`/`${env:...}` 在启动前/快照后按阶段解析并报错，不静默为空。

**GUI 作者数据流（第 14 轮）**：空态 → `new_draft_protocol()`；`add_step_from_current()`（launch/run）或 `add_custom_step("exec"/"write")` → 编辑器写 `Protocol` 模型
→ `add_variable()/remove_variable()`/`_VariableDialog`/协议属性编辑 → `save()` 原子落盘。实验用 `build_protocols.py` 只走这条 GUI 层 API/控件路径生成 10 份协议（不手写 JSON）；`verify_protocols.py` 用真实 `MainWindow` 自动加载 + 启动/停止核验。

### 3.2 开发工具

`DevTools` 从主窗读取所选包的 ws_rel，未选择时沿用协议工作区推断。编辑器绑定目录，保存冲突阻止构建。构建在独立 Worker 与 ProcessManager 内执行，取消走分级停止，成功发 built 触发原有强制扫描。切换工作区或退出前必须处理未保存内容与构建。

原生工具与协议会话分开管理进程。PyQt6 主窗只托管子进程报告的 X11 窗口，系统 Qt5 插件在自己的进程运行。图每 3 秒刷新一次。X11 的临时隐藏与真正关闭分开处理，页签销毁时取消任务。RViz2 使用独立窗口，避开外部 OpenGL 上下文重挂载。

监控从会话取环境副本或自行获取工作区环境。改变采样目标通过 stdin 发送，图与样本从 stdout JSON 行传回。Worker 只保留最新帧，界面由 QTimer 更新。关闭窗口或协议重新连接通过 Event 取消旧探针。core 不依赖 GUI。

## 4. 想扩展时改哪里

| 需求 | 落点 | 注意 |
|---|---|---|
| 新增一种「启动对象」（如 rosbag 播放） | `core/launch_cmd.py` 加 `build_*_argv`；`gui/main_window.py::_on_item_clicked` 分支 | 保持 argv 列表化、不经 shell |
| 支持新的包类型/构建系统 | `core/workspace.py::_discover_executables_src` | 只加发现逻辑，不改扫描骨架 |
| 换 UI 框架（Web/TUI） | 只重写 `gui/`；`core/*` 原样复用 | `core` 无 Qt 依赖是硬约束 |
| 加参数说明/单位（P1 待做） | `core/launch_args.py::LaunchArg` 加字段；`arg_form` 展示 | 解析来源是 launch 注释与 declared default |
| 加主题 | `gui/themes.py::TOKENS` 加一套色板 | 组件样式一律走 token，禁手写色值 |
| 新增协议步骤类型 | `core/planner.py::Planner.plan` 加分支；`docs/PROTOCOL.md` 更新 kind 表 | 仍然只允许 argv 列表，禁止新增 shell 字符串 |
| 支持新的自动变量生成器 | `core/template.py` + `core/protocol.py` 的 auto 校验/求值 | 生成器名要求穷举校验；未知 generator 必须是加载错误 |
| 协议里加就绪检查类型 | `core/runner.py::Ros2ReadyProbe` + `ReadySpec` 校验 | 探测必须有超时/可取消；只在 session Worker 里跑 |

## 5. 移植到别的机器 / 别的项目

1. **依赖**：Python ≥3.10、PyQt6、`lark`（launch 解析）；ROS 2（Jazzy/Humble 均可）。
2. **入口**：`python -m fast_ros2_launch.app`；系统库缺失（`libxcb-cursor`）时
   `app.py::_ensure_qt_libs` 会带上本地目录 `os.execv` 自愈一次。
3. **环境**：`scripts/fast-ros2-launch.sh` 负责 `exec` 前 export 库路径 + `source` ROS
   setup.bash；描述解析子进程继承这个环境（运行环境约定）。
4. **配置**：工作区列表在 `$XDG_CONFIG_HOME/fast_ros2_launch/workspaces.json`；
   可用 `FRL_CONFIG_DIR` 覆盖（测试必须覆盖，见配置目录约定）。
5. **只搬逻辑**：只想复用「扫描 + 起停进程」的，直接拷 `core/` 八个模块 + `log.py`，
   不引入任何 Qt 依赖。

## 6. 当前已知边界（诚实清单）

- `gui/themes.py::build_qss` 仍是一个 248 行的长函数（QSS 层叠，拆分需抓真屏比对，未做）。
- `core/workspace.py` 的 `to_dict/from_dict` 目前只服务缓存与测试，无生产调用点（`ws_rel` 已能往返）。
- launch 描述子进程超时为 8 秒，可终止同组进程，无法阻止代码访问本机或创建独立会话。仅解析可信工程。
- 小文件读写在 GUI 操作时同步完成。限制 1 MiB，慢速网络挂载仍可能延迟。编辑器比较原始字节后原子替换，无法锁定其他程序在最后检查与替换之间的写入。
- 监控反映当前协议基础环境，不跟随单独步骤内覆写的域。单探针每秒汇报，超过 12 秒无帧提示重新连接。
- `src/` 下的包目录符号链接不支持（`rglob` 不跟随）。
- `core/discovery.py::discover_workspaces` 属「留 core 备用」，UI 不再暴露。
- 参数说明/单位/默认值标记、需终端键盘输入的 launch 标注、工具坞：**未实现**（组合启动已由 V2 启动协议覆盖）。
- 协议 v1 不做条件/DAG/远程/每步自定义停止信号；`ready` 只支持 topic/service/node；未知字段只告警不自动修；协议首次启动没有 sha256 信任确认（自动加载不执行，启动需用户点击，信任模型见 `docs/PROTOCOL.md` §12）。
- 协议保存前用 mtime 检测外部手改（覆盖/重新加载/取消），但**不自动生成 `.bak`**；保存冲突检测只在编辑同一路径时生效。
- 会话收尾只清理「会话期间见过」的进程组：root 若在 0.1s 采样窗口内立即 `setsid` 子进程并退出，该独立会话组可能来不及记入 tracking，成为已知边界（reviewer-tests 复现 1 例；正常 ros2 launch/gz 启动窗口足够）。
- 协议面板支持**变量新增/删除**、自定义 `exec`/`write` 步骤、`ready` 编辑、协议属性编辑；`run` 位置参数仍走一行 shlex 文本，`exec` argv 仍走一行 shlex 文本。
- installed launch 的 `ros2 launch <pkg> <relpath>` 曾因 CLI 基准是 `share/<pkg>/launch/` 而整体失败；第 14 轮起所有 launch 统一传绝对路径（`core/launch_cmd.py`），source/installed 都可用。
