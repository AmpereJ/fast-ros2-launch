# 启动协议（fast_ros2_launch.json）规范 v1.0

> 这是 fast-ros2-launch 的**标准启动协议**：放在每个 ROS 工程里的一份 JSON，描述
> 「环境怎么准备 → 依次启动什么 → 可调哪些参数 → 怎么停」。
> app 打开工作区时自动发现并加载；用户点一次「启动全部」即可按序起栈，停止时逆序收尾。
>
> 状态：**协议 v1.0；实现版本 v2.2.1**（监控可跟随会话环境）。实现见 `core/protocol.py`、`core/template.py`、
> `core/planner.py`、`core/runner.py`；界面见 `gui/protocol_panel.py`。

---

## 学习工程的可选扩展（v2.2.0）

在两个 agent 步骤上分别添加 `"x-agent-mode": "train"` 与 `"x-agent-mode": "test"`。每种最多一个，不能同时启用。二者齐备时主窗显示模式选择器。「仅仿真」同时关闭两个入口，其余步骤及变量保持原值。手动勾选任一入口会取消另一个。普通 v1.0 协议无需改动。

测试步骤使用 `test_session` 字符串变量。运行测试前必须填写会话，如果声明了 `algorithm`，会话名称需要匹配算法。回合值由工程解释，`ackermann_drl_ws` 的 0 表示最新权重，其他工程需填真实回合。只加载可信的模型文件。切换模式不写盘，保存时沿用 enabled 和 presets 语义。

## 1. 设计原则

1. **一个工程一份协议**：文件名固定 `fast_ros2_launch.json`，放在工程根或 colcon 工作区根。
2. **纯数据、无脚本**：只有声明式的步骤与参数；不写 shell 字符串（`argv` 列表，`shell=False`）。
3. **可移植**：路径用相对路径 + 模板变量；用户可调的值集中在 `variables`。
4. **可逆**：步骤按声明顺序启动，停止时按启动逆序（后启动先停）。
5. **可失败**：每步可声明等待时间与就绪检查；必需步骤失败会停掉已启动的步骤并明确报错。
6. **不静默**：未知变量引用、无效类型、找不到的 launch 文件、解析不了的 `pkg_prefix/pkg_share`，都在启动前报错，而不是传空串；`run` 步骤的 package/executable 由 `ros2 run` 自己解析，找不到时该步启动后立即以非 0 退出，不会静默当空串。
7. **向前兼容**：未知字段原样保留（保存不丢数据）；不认识的协议版本直接拒绝并说明支持版本。

---

## 2. 文件命名、位置与发现

- 文件名：**`fast_ros2_launch.json`**（可见文件，不隐藏；UTF-8，JSON）。
- 建议位置：工程根目录（可含 colcon 子工作区，如 `ddpg_drlnav/fast_ros2_launch.json`），
  或单一 colcon 工作区根（`<ws>/fast_ros2_launch.json`）。
- 发现算法（对当前工作区 `W`，扫描完成后执行）：
  1. `W/fast_ros2_launch.json`；
  2. `W` 的祖先目录（最多 2 层，如 `ddpg_drlnav/fast_ros2_launch.json` 之于 `ddpg_drlnav/jazzy`）；
  3. `W` 的子工作区根（`src/` 或 `install/setup.bash` 存在，向下最多 2 层）里的协议文件；对每个找到的子工作区根 `S`，还检查 `S` 的 ≤2 层祖先（不越出 `W`）里的 `fast_ros2_launch.json`（例如 `W=~/Codes/ROS` 时能找到 `ddpg_drlnav/fast_ros2_launch.json`，虽然 `ddpg_drlnav` 本身不是 ws 根）。
  依次取第一个**能通过加载校验**的候选；坏候选的错误信息保留给界面提示，不阻止继续找下一个。
- **匹配约束**：协议里 `workspace`（缺省 `"."`）相对协议文件所在目录解析为 `P`；
  只有 **`P == W` 或 `P` 位于 `W` 内** 时才认为该协议属于这个工作区。
  （协议声明的工作区必须就是当前工作区或它的子工作区；放在父目录、却声明 `workspace: "."` 的协议不会被套到子工程上。）
  例：`W=ddpg_drlnav` 命中 `ddpg_drlnav/fast_ros2_launch.json`（`workspace:"jazzy"`）；
  `W=ddpg_drlnav/jazzy` 命中同一份；`W=~/Codes/ROS` 也会命中（先发现子工作区 `jazzy`，再查它的祖先 `ddpg_drlnav`）。
- 自动加载**不执行任何东西**；只在用户点「启动全部」时执行。
- 界面走 `load_for_workspace`：单个候选的路径/读取异常（含 symlink loop、目录当文件）转为问题记录，不抛；**直接调用 `discover_protocols`** 只做发现不做 I/O 兜底（低危 API 边界）。

---

## 3. 顶层结构

```json
{
  "protocol": "fast-ros2-launch/protocol",
  "version": "1.0",
  "name": "工程名 · 一句话用途",
  "description": "可选说明",
  "workspace": "jazzy",
  "environment": { "setups": ["..."], "vars": {"K": "V"} },
  "variables": [ { "name": "stage", "type": "int", "default": 4, "min": 1, "max": 10 } ],
  "steps": [ { "id": "gz", "kind": "exec", "argv": ["gz", "sim", "..."] } ],
  "stop": { "order": "reverse", "interrupt_wait_seconds": 3.0, "term_wait_seconds": 2.0 },
  "presets": [ { "name": "默认", "values": {"stage": 4} } ]
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `protocol` | 是 | 固定 `"fast-ros2-launch/protocol"` |
| `version` | 是 | 当前只支持 `"1.0"`；其它值报错并给出支持版本 |
| `name` | 是 | 非空显示名 |
| `description` | 否 | 说明文本 |
| `workspace` | 否 | 相对协议文件目录的 colcon 工作区根；缺省 `"."`。用于环境回退、launch 解析与发现匹配 |
| `environment` | 否 | 见 §5；**缺省**时按 v1 规则自动（发行版 + 工作区 setup） |
| `variables` | 否 | 见 §6；`name` 必须唯一 |
| `steps` | 是 | 非空数组；`id` 必须唯一 |
| `stop` | 否 | 见 §8 |
| `presets` | 否 | 见 §9；`name` 必须唯一；可含 `steps` 开关 |

**未知字段**：任何层级出现未识别字段都不报错，原样保留，保存时写回（向前兼容）；加载时给出 **warning**（带字段路径 + 拼写相近的候选），`x-` 前缀字段视为扩展、不告警。
**重复键**：同一 JSON 对象里出现重复键 → 加载报错（Python 默认静默取后者，必须拦住）。
**路径基准**：所有相对路径（`workspace`、`setups`、`cwd`、`path`、写文件的 `path`）一律相对**协议文件所在目录**（即 `${project_root}`），与当前工作区无关。

---

## 4. 模板语法

任何“值字符串”都支持模板：`environment.setups[]`、`environment.vars` 的值、步骤的 `args`（launch 的对象值 / run 的数组项）、`ros_args` 的值、`argv` 的每一项、`env` 的值、`cwd`、`path`、`launch_file`、`ready.name`、`content`。变量默认值（`variables[].default`）不是模板；`package` / `executable` / `id` 是字面量，不展开模板。

| 写法 | 含义 |
|---|---|
| `${name}` | 变量 `name` 的最终字符串值（`variables` 里声明的名字） |
| `${project_root}` | 协议文件所在目录的绝对路径 |
| `${workspace_root}` | `project_root / workspace` 的绝对路径（`workspace` 缺省时 = `project_root`） |
| `${run_id}` | 本次会话自动生成的短 id（如 `frl-20261219-130501-a1b2`） |
| `${env:NAME}` | 环境变量 `NAME`：在 `environment.setups` 里（快照前）读 **app 进程环境**；在 `environment.vars` 与步骤字段里（快照后）读 **setup 快照环境**（已 source、尚未叠加协议 `vars`）。**未设置 → 报错**；要默认值请写 `${env:NAME:-fallback}`（`fallback` 可为空）。要引用协议变量请用 `${变量名}`，不要用 `${env:变量名}` |
| `${pkg_prefix:PKG}` | 环境快照后执行 `ros2 pkg prefix PKG` 得到的包前缀（如 `.../jazzy/install/turtlebot3_gazebo`） |
| `${pkg_share:PKG}` | `pkg_prefix` 下的 `share/PKG`（等价 `${pkg_prefix:PKG}/share/PKG`） |
| `$$` | 字面量 `$`（`$${x}` → `${x}`，不展开） |

- 未知变量 / 未知占位符：**加载校验时报错**（`steps[2].argv[3]: 未定义变量 ${foo}`）。
- `environment.setups[]` 在**环境快照之前**渲染，没有包解析器：只能用 `${变量}`/`${project_root}`/`${workspace_root}`/`${run_id}`/`${env:...}`/`$$`；**不能用 `${pkg_prefix:...}` / `${pkg_share:...}`**（加载可通过，启动 plan 会报 `PlanError`）。包路径请放 `environment.vars` 或步骤字段。
- `pkg_prefix` / `pkg_share` 在**环境快照之后**解析；解析失败（包未构建/未 source）→ 启动失败并显示 `ros2 pkg prefix` 的错误输出。**绝不静默为空串**。
- 值转字符串规则（**只发生在 argv/env 边界**）：`bool` → `"true"/"false"`；`int` → 十进制；`float` → 最短可往返十进制（如 `0.0003`）；`string/enum` → 原样。
  - ⚠ 有些工程用 `0/1` 读环境变量（如 `DRLNAV_DT_DEBUG == '1'`）。这类开关请声明成 `int`（`min:0, max:1`）或 `enum ["0","1"]`，**不要**用 `bool`（会传成 `"true"` 而静默失效）。
- **文件里只写 JSON 原生类型**：`variables[].default`、`presets[].values` 的 `bool` 必须是 `true/false`、数字必须是数字（不允许 `"true"`/`"1"`/`"yes"`）；`args` / `ros_args` 的值可以是 JSON 标量（字符串/数字/布尔），边界统一转字符串；`environment.vars` 的值必须是字符串模板。界面输入是字符串，按声明类型做宽松解析后校验（这是唯一的宽松入口）。

---

## 5. 环境（environment）

```json
"environment": {
  "setups": ["/opt/ros/${ros_distro}/setup.bash", "${workspace_root}/install/setup.bash"],
  "vars": {
    "ROS_DOMAIN_ID": "${ros_domain_id}",
    "GZ_PARTITION": "${partition}",
    "GZ_SIM_RESOURCE_PATH": "${pkg_share:turtlebot3_gazebo}/models:${pkg_share:turtlebot3_gazebo}"
  }
}
```

- `setups`：**按顺序** source 的 setup 脚本（在独立 bash 子进程里 source 后 dump 环境快照，同 v1 机制）。
  - 缺省（字段不存在）：回退到 v1 自动规则（`/opt/ros` 最新发行版 + `<workspace_root>/install/setup.bash`）；**回退也找不到任何脚本 → 启动失败**（不静默继承 app 环境）。
  - 显式 `[]`：不 source，直接继承 app 环境（用于不依赖 ROS 的步骤/测试）。
  - 路径不存在 → 启动失败，错误里带出具体路径。
  - `setups` 里**不能**用 `${pkg_prefix:...}` / `${pkg_share:...}`（快照前无包解析器；启动 plan 报 `PlanError`）；`${变量}`/`${env:...}` 可用。
- `vars`：在快照之后覆盖到环境上的键值（优先级：继承环境 < setup 脚本 < 协议 `vars` < 步骤 `env`）。
  - 支持 `${pkg_share:…}`（在快照之后解析）。
- 环境变量只在**本会话子进程**生效；不修改 app 自身环境。

---

## 6. 变量（variables）

```json
{ "name": "lr", "label": "学习率", "type": "float", "default": 0.0003,
  "min": 0.000001, "max": 1, "step": 0.0001, "unit": "—",
  "description": "DDPG 的 DRLNAV_LR；>1e-3 有 actor 饱和风险" }
```

| 字段 | 说明 |
|---|---|
| `name` | 必填，`^[A-Za-z_][A-Za-z0-9_]*$`；不能是保留名 `project_root` / `workspace_root` / `run_id` / `env` / `pkg_prefix` / `pkg_share` |
| `type` | 必填：`string` \| `int` \| `float` \| `bool` \| `enum` |
| `default` | JSON 标量；`enum` 必须在 `choices` 里。缺失或 `null`：有 `auto` 则启动时自动生成，否则加载报错 |
| `choices` | `type=enum` 必填，非空标量数组 |
| `min` / `max` | `int`/`float` 可选（含端点） |
| `step` | 可选，UI 步进提示（不做强校验） |
| `label` / `description` / `unit` | 可选，展示用 |
| `group` | 可选，界面分组标题（如 `"基础"` / `"高级"`）；无语义作用 |
| `auto` | 自动取值生成器（见下表）。`default` 为 `null`/缺失时启用自动；`default` 给了具体值则用手填值，自动仅作为界面可勾选的备选 |

**类型校验**（启动前 + 界面保存前）：

- **文件内**（`default` / `presets[].values`）必须是声明的 JSON 原生类型：`int` 只收整数（拒绝 `1.5` 与字符串 `"1"`）、`float` 收整数或小数、`bool` 只收 `true/false`、`string` 只收字符串、`enum` 严格等于 `choices` 之一（按 JSON 值比较）。
- **界面/会话覆盖值**是字符串：`int` 拒绝 `"1.5"`，`float` 接受整数；`bool` 接受 `true/false/1/0/yes/no/on/off`（大小写不敏感），传出统一 `true/false`；`enum` 按字符串匹配 `choices`。
- 超出 `min`/`max` → 报错。
- 超过 `int32`（-2147483648..2147483647）的整数**不允许**（避免 Qt 控件溢出；启动前报错，UI 用文本框不截断）。

**自动生成器（`auto`）**：

| generator | 参数 | 语义 |
|---|---|---|
| `free_ros_domain_id` | `min`（默认 130）、`max`（默认 229） | 扫描 `/proc/*/environ` 里所有 `ROS_DOMAIN_ID`，取区间内最小的空闲值；全占用则回退 `min` 并在结果里带 warning |
| `run_id` | 无 | 每次会话生成 `frl-YYYYMMDD-HHMMSS-xxxx`（4 位随机 hex） |

- `auto` 变量生效值在**每次启动时**计算；界面可勾选「自动」（对应 `default=null`）或改为手填具体值（写入 `default`，`auto` 定义保留以便再切回自动）。
  - 界面勾选「自动」但**尚未保存**时直接启动：本次启动也按自动生成（启动用协议深拷贝把该变量 `default` 置 null），未保存的编辑不会写盘。

**保存语义**：界面上有「保存当前参数为默认值」勾选（默认勾选）。勾选时点「保存协议」→ 当前变量值按声明类型写回 `variables[].default`（仍为自动的保持 `null`）；取消勾选则只保存结构/步骤/env，不动 `default`。`presets` 不受影响；应用预设不会自动改 `default`。

---

## 7. 步骤（steps）

```json
{
  "id": "bridge",
  "name": "ros_gz_bridge",
  "kind": "run",
  "enabled": true,
  "optional": false,
  "settle_seconds": 3,
  "ready": { "kind": "topic", "name": "/clock", "timeout_seconds": 30 },
  "package": "ros_gz_bridge",
  "executable": "parameter_bridge",
  "args": ["/world/default/set_pose@ros_gz_interfaces/srv/SetEntityPose"],
  "ros_args": { "config_file": "${pkg_share:turtlebot3_drl}/config/ros_gz_bridge.yaml", "use_sim_time": "true" }
}
```

### 7.1 公共字段

| 字段 | 说明 |
|---|---|
| `id` | 必填，`^[A-Za-z0-9][A-Za-z0-9_.-]*$`，数组内唯一；运行面板与事件用 |
| `name` | 可选显示名（缺省 = `id`） |
| `kind` | 必填：`launch` \| `run` \| `exec` \| `write` |
| `enabled` | 可选，默认 `true`；`false` 时跳过（界面用复选框切换） |
| `optional` | 可选，默认 `false`；`true` 时该步失败不中止会话（报 warning，继续） |
| `settle_seconds` | 可选，默认 `0`，范围 0–600；进程启动后等这么久再进入下一步（期间每 0.1 s 检查进程是否早退，可被取消打断） |
| `ready` | 可选，就绪检查（见 7.3） |
| `cwd` | 可选；相对 → `project_root`；缺省 `project_root` |
| `env` | 可选；只作用于该步骤，支持模板 |

**失败语义**：`optional=false` 的步骤「起不来 / settle 期内退出（即使退出码 0）/ 就绪超时」→ 立即停止已启动的步骤（逆序），会话失败并说明原因；`optional=true` → 记为 `optional_failed`，继续后续步骤。全部步骤启动后（会话进入运行态）若必需步骤退出：**退出码 0 → 视为正常收尾**（停掉其余步骤，结果 `finished`）；**非 0 → 失败**（停掉其余，结果 `failed`）。运行段可选步骤自行退出：**退出码 0 → `done`，非 0 → `optional_failed`，均继续**（不改变 session 终态）。运行中用户单行停止某个必需步骤，按该步退出码走同一规则。

### 7.2 四种 kind

**`launch`**：
```json
{ "kind": "launch", "package": "turtlebot3_drl",
  "launch_file": "launch/drlnav_env.launch.py",
  "prefer": "src",
  "args": { "stage": "${stage}", "use_sim_time": "true" } }
```
- `package` 必填；`launch_file`（相对包根，如 `launch/x.launch.py`）与 `path`（模板路径，相对 `project_root` 或绝对）二选一。
- `args`：`name → 标量`，传成 `name:=value`（argv 原样，不加引号，同 v1 参数约定）。
- `prefer`：`"src"` | `"inst"`，仅 `launch_file` 模式生效；缺省 `inst`。解析：
  1. 找已安装：`<ws>/install/<pkg>/share/<pkg>/<launch_file>` 或 `<ws>/install/share/<pkg>/<launch_file>` → `ros2 launch <abs path> args...`；**不再使用 `ros2 launch <pkg> <relpath>`**：ROS2 CLI 的 relpath 基准是 `share/<pkg>/launch/`，而扫描 relpath 相对 `share/<pkg>`，会多拼一层 `launch/`（v2.1.0 实测修复）；
  2. 找源码：`<ws>/src` 下（深度 ≤3）`package.xml` 名为 `<pkg>` 的包目录 → `ros2 launch <abs path> args...`；
  3. 两者都存在时按 `prefer` 选；找不到 → 启动失败（错误里列出找过的路径）。
- `path` 模式：`ros2 launch <解析后绝对路径> args...`。

**`run`**：
```json
{ "kind": "run", "package": "turtlebot3_drl", "executable": "train_agent",
  "args": ["ddpg"], "ros_args": { "use_sim_time": "true" } }
```
- 命令：`ros2 run <pkg> <exe> [args...] [--ros-args -p k:=v ...]`；`ros_args` 为空则不加 `--ros-args`（同 v1 `build_run_argv` 约定）。

**`exec`**：
```json
{ "kind": "exec", "argv": ["gz", "sim", "-r", "-s", "-v", "2",
  "${pkg_share:turtlebot3_gazebo}/worlds/turtlebot3_drl_stage${stage}/${model}_gz.sdf"] }
```
- `argv` 必填、非空、字符串数组；**不经 shell**（`shell=False`），不支持管道/重定向/通配符。

**`write`**：
```json
{ "kind": "write", "path": "/tmp/drlnav_current_stage.txt", "content": "${stage}\n" }
```
- 把 `content`（模板）写入 `path`（相对 `project_root` 或绝对），父目录必须存在；同目录临时文件 + `os.replace` 原子替换（避免读方看到半写内容，`/tmp/drlnav_current_stage.txt` 会被 environment 无回退读取）；是**步进动作**，不产生进程。
- **相对路径不得逃出 `project_root`**（`..` 越界 → 报错）；绝对路径允许（目标工程硬编码的 `/tmp/...` 属必要），但加载时给 warning 并在界面提示。
- 用途示例：ddpg_drlnav 的 `environment`/`gazebo_goals`/`agent` 从 `/tmp/drlnav_current_stage.txt` 读 stage。

### 7.3 就绪检查（ready）

```json
"ready": { "kind": "topic", "name": "/clock", "timeout_seconds": 30, "interval_seconds": 1 }
```
- `kind`：`topic` | `service` | `node`；`name` 必填（有无前导 `/` 均可，按规范化后精确匹配）。
- 判定：在**本会话环境**里执行 `ros2 topic list` / `ros2 service list` / `ros2 node list`（带 `--no-daemon --spin-time 1.5`），输出行中存在该名字（规范化前导 `/`）即就绪。
  - `--no-daemon` 避免依赖/污染 ros2 daemon；`--spin-time 1.5` 是必要的：Jazzy 的 `DirectNode` 默认只自旋 0.5 s，真实栈实测会瞬态漏掉 `/step_comm`、`/cmd_vel`（重跑通过）。
- 轮询直到 `timeout_seconds`（默认 30，范围 0.5–600）；`interval_seconds`（默认 1，范围 0.5–60）。每次探测是带超时的独立子进程（约 2–3 s），所以只为关键步骤配 `ready`，其余用 `settle_seconds`。
- 就绪前进程退出 → 按失败处理；`optional=true` → 记 warning 继续。取消 → 立即结束等待。
- 无 `ready` 时只用 `settle_seconds`（固定等待，照抄已验证脚本的秒数）。

---

## 8. 停止（stop）

```json
"stop": { "order": "reverse", "interrupt_wait_seconds": 3.0, "term_wait_seconds": 2.0 }
```
- `order`：仅支持 `"reverse"`（缺省；按启动逆序，后启动先停）。
- 停止由 `ProcessManager` 执行：对每个进程组集合 `SIGINT → 等 interrupt_wait_seconds → SIGTERM → 等 term_wait_seconds → SIGKILL`（v1 进程约定）。
- 触发：用户点「停止全部」/ 协议面板「停止」/ 失败 / 关窗；失败与取消同样逆序停掉所有已启动进程。
- 停止后进程仍留在运行面板（状态 `已停/异常`），可「清除」；再次启动会新建一套步骤与进程。
- 不 `pkill -f`、不碰会话外进程（只停本会话启动的 handle）。

---

## 9. 预设（presets）

```json
"presets": [
  { "name": "默认 · stage4 训练", "description": "run.sh 默认", "values": {"stage": 4, "batch": 256},
    "steps": {"gz-gui": false, "train-agent": true} },
  { "name": "快速观察", "values": {"observe": 100, "batch": 64} },
  { "name": "只起栈（不训练）", "steps": {"gz-gui": false, "train-agent": false} }
]
```
- `values`：`变量名 → JSON 原生标量`；应用时做与变量相同的类型/范围校验；未知变量名/非法值 → 报错（不静默忽略）。
- `steps`（可选）：`step_id → bool`，应用预设时一并设置这些步骤的 `enabled`；未知 step id / 非 bool → 报错。
- 应用预设只改界面当前值（变量 + 启用开关），不写盘；点「保存协议」才按勾选把当前变量值写入 `default`。可「保存当前为预设」（写入 `presets`，含当前启用开关）。
- 预设值可显式覆盖 `auto` 变量（应用后该变量变为手填值）。

---

## 10. 校验与错误

- 加载时错误（拒绝加载，消息带 JSON 路径）：
  - JSON 语法错误（带行列号）；`protocol`/`version` 不匹配；`name` 为空；
  - `variables` 重名、非法 `name`/`type`、`enum` 缺 `choices`/默认不在 `choices`、`default` 类型错误、越界、`auto` 缺 generator / 未识别的 generator；
  - `steps` 为空、`id` 重名/非法、未知 `kind`、缺少该 kind 的必填字段、`argv` 为空、`args` 非对象/`argv` 非数组；
  - 模板里引用了未定义变量 / 未识别占位符；
  - 数值范围越界（`settle_seconds`、`timeout_seconds`、`stop` 等待）；
  - `ready.kind` 未知；`stop.order` 非 `reverse`。
- 启动时错误（`ProtocolError` 文案友好）：setup 不存在；launch 找不到；`pkg_share` 解析失败；`write` 父目录不存在；实际变量值非法；`${env:NAME}` 未设置且无 `:-` 默认。
- **warning（不阻止加载，界面/日志展示）**：未知字段（带 did-you-mean；`x-` 前缀免警告）；`exec`/`write` 的外部绝对路径；`environment.setups` 为空但步骤依赖 ROS 之类无法静态判定的情况不做猜测。
- 未知字段保留、不报错；**不因未知字段拒绝加载**（只在保存时原样写回）。

---

## 11. 保存

- 写盘：`json.dumps(..., ensure_ascii=False, indent=2) + "\n"`；同目录临时文件 + `os.replace` 原子替换；权限沿用旧文件（若存在）。
- 字段顺序：按本文档的字段顺序输出已知字段，未知字段按原顺序附后。
- 保存不丢未知字段（顶层、variable、step、environment、stop、preset 均保留）。
- 保存前校验；校验失败拒绝写盘并返回错误列表。
- 协议文件只由 app 的「保存协议」或用户手改；app 不会自动改写协议文件（除用户触发保存）。
- 保存前若目标文件 mtime 与本次加载/上次保存时不同（被手改或另一窗口保存）→ 弹「覆盖保存 / 重新加载 / 取消」；取消不写盘；重新加载放弃界面未保存修改；**不自动生成 `.bak`**。
- 新建草稿在盘上尚无 mtime 基线：若保存前同路径突然出现文件，冲突检测无法感知（按覆盖处理）；加载已有协议后总有基线。
- 界面侧另有一致性闸：步骤列表的行 id 多重集与模型不一致（拖放中间态/丢步）时拒绝保存与启动，绝不拿旧顺序/少一步的列表写盘。

---

## 12. 安全边界

- **自动加载 ≠ 自动执行**：打开工作区只读取/校验/展示；任何进程只在用户点「启动全部」后启动。
- 无 shell：所有命令以 argv 列表执行（`shell=False`），普通 argv 的引号、`$` 和 `|` 都按字面量传递。若显式启动 `bash -c`，脚本由 Bash 解释，可变数据应使用独立位置参数传入。
- `exec` 与 `write` 步骤能运行本机程序和写文件 —— 协议文件等价于工程里的脚本，**按自己的工程代码同等级别信任**。界面会展示步骤清单（含命令/写入目标）。
- 停止只作用于本会话启动的进程（handle/进程组），不做按名字的全局 `pkill`。
- 读取协议不联网、不执行 launch 解析；`pkg_share` 在启动时用 `ros2 pkg prefix` 解析。

---

## 13. 完整示例（节选）

```json
{
  "protocol": "fast-ros2-launch/protocol",
  "version": "1.0",
  "name": "ddpg_drlnav · DDPG stage4 训练栈",
  "workspace": "jazzy",
  "environment": {
    "setups": ["/opt/ros/${ros_distro}/setup.bash", "${workspace_root}/install/setup.bash"],
    "vars": {
      "ROS_DOMAIN_ID": "${ros_domain_id}",
      "GZ_PARTITION": "${partition}",
      "TURTLEBOT3_MODEL": "${model}",
      "GZ_SIM_RESOURCE_PATH": "${pkg_share:turtlebot3_gazebo}/models:${pkg_share:turtlebot3_gazebo}"
    }
  },
  "variables": [
    { "name": "ros_distro", "type": "enum", "choices": ["jazzy"], "default": "jazzy" },
    { "name": "ros_domain_id", "type": "int", "default": null,
      "auto": { "generator": "free_ros_domain_id", "min": 130, "max": 229 } },
    { "name": "partition", "type": "string", "default": null, "auto": { "generator": "run_id" } },
    { "name": "stage", "type": "int", "default": 4, "min": 1, "max": 10 },
    { "name": "model", "type": "enum", "choices": ["burger", "waffle", "waffle_pi"], "default": "burger" }
  ],
  "steps": [
    { "id": "stage-file", "kind": "write", "path": "/tmp/drlnav_current_stage.txt",
      "content": "${stage}\n" },
    { "id": "gz", "name": "Gazebo server", "kind": "exec",
      "argv": ["gz", "sim", "-r", "-s", "-v", "2",
               "${pkg_share:turtlebot3_gazebo}/worlds/turtlebot3_drl_stage${stage}/${model}_gz.sdf"],
      "settle_seconds": 6 },
    { "id": "bridge", "kind": "run", "package": "ros_gz_bridge", "executable": "parameter_bridge",
      "args": ["/world/default/set_pose@ros_gz_interfaces/srv/SetEntityPose"],
      "ros_args": { "config_file": "${pkg_share:turtlebot3_drl}/config/ros_gz_bridge.yaml",
                    "use_sim_time": "true" },
      "settle_seconds": 3, "ready": { "kind": "topic", "name": "/clock", "timeout_seconds": 30 } }
  ],
  "stop": { "order": "reverse", "interrupt_wait_seconds": 3.0, "term_wait_seconds": 2.0 }
}
```

完整可运行版见任意真实工程里的 `fast_ros2_launch.json`（字段见上）。

---

## 14. v1 的边界（明确不做）

- 不做条件表达式（`when`）、循环、依赖图（DAG）——只有线性顺序 + `enabled`/`optional`。
- 不做每步自定义停止信号/停止超时（全局 `stop` 统一）。
- 不做日志正则就绪检查（只有 topic/service/node）。
- 不做远程（SSH/Docker）目标。
- 不把协议自动同步到 Git；不自动创建/修改 launch 文件。
- 不做任意 shell 步骤；需要多步 shell 逻辑时，请把脚本放工程里，用 `exec` 调用它（并自行承担信任）。
