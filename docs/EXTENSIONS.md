# 拓展功能清单（EXTENSIONS）

> 按主题分组；每项标注 **价值 / 成本 / 关键技术点**，并注明可借鉴的参考实现（见 [REFERENCE_ANALYSIS.md](REFERENCE_ANALYSIS.md)）。
> 这些是 P0 之后的「弹药库」，单开工程时按需取用。

---

## 开发工具路线（v2.2.0）

v2.2.0 已复用 rqt 的图、曲线、日志、参数、话题和图像插件及 RViz2。平台补充只读服务流向、单话题采样、模式切换、编辑和构建。下面是后续建议，按开发中排查问题的顺序排列。

| 顺序 | 使用场景 | 建议验收 |
|---|---|---|
| 1 | 有发布者却没有数据 | 对比端点 QoS 和类型，标明不匹配的两端，能区分无发布者与发现延迟 |
| 2 | 多节点链路排查 | 把服务列表筛选条件与 rqt_graph 中选中的节点联动，区分发现连接和实际流量 |
| 3 | 对照两次调参效果 | 记录短时间窗的 Hz、带宽和消息间隔分位数，切换域时分段，默认不留消息正文 |
| 4 | 运行时参数调试 | 复用 rqt_reconfigure，补充变更前后快照，允许按选择导出 YAML |
| 5 | 修复构建错误 | 从日志中的文件和行号跳回编辑器，限制在当前工作区内，保留未保存修改 |

## A. 参数体验（最值得投的第二棒）

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **类型推断与控件映射** | 高 | 中 | 依 launch 参数默认值推断类型：bool→switch、int/float→spinbox、有 choices→下拉、否则文本框；`launch.conditions`/`choices` 从 describe API 提取 |
| **参数预设/方案** | 高 | 低 | 表单右上「保存为方案」，JSON 持久化；同一 launch 可存多套（仿真/真机/调试） |
| **上次值记忆** | 高 | 低 | 按 `pkg::launch文件` 键记最后提交值，下次预填（参考：Browser 表单的自动填充心智） |
| **参数校验** | 中 | 中 | 用 XML Schema / ast 常量做类型与枚举预检；提交前标红非法值；YAML 标量规则复用 `_fmt_arg`（ROS2_app_launcher L1098） |
| **必选参数高亮** | 中 | 低 | launch 中无 default_value 的参数标记「必填」，未填禁止启动 |
| **说明文字与悬浮** | 中 | 低 | description 显示在控件旁/悬浮；长文本截断+全文 tooltip（ROS2_app_launcher ArgDialog 已做雏形） |
| **参数从 include 传递** | 中 | 高 | 解析 `IncludeLaunchDescription` 的 `launch_arguments` 映射：父文件把哪些参数传给了子文件，表单联动展示（launch 描述树已有此数据，ros2launch_gui 的 Launch Arguments 分组） |

## B. 启动编排与组合

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **组合启动（Scenario）** | 高 | 中 | 用户拖入多个启动对象组成组：每组含顺序、延时、各自参数；一键全启/全停（停止按组整体 killpg） |
| **延时/顺序控制** | 中 | 低 | 组合组内按配置延时依次启动；参考 Ros2_Robot `TimerAction` 分段策略（launch_manager.py L1091–1112） |
| **一键全停** | 高 | 低 | 运行面板「Stop All」：遍历运行注册表反向序停止；每组并发降级 SIGINT→SIGTERM |
| **条件启动** | 中 | 中 | 基于环境变量（如 `ROS_DISTRO`、设备存在性）的组合条件开关 |
| **导出启动命令** | 中 | 低 | 「复制命令」按钮：输出等价 `source ... && ros2 launch ...` 一行命令，供脚本/文档复用 |

## C. 运行体验增强

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **内嵌流式日志** | 高 | 中 | pty 捕获（rosman `pty.openpty()` L83）+ QThread 批量 flush（ros2_gui_manager 500ms/200 行缓冲）+ ANSI 转义着色（qt 文本浏览器） |
| **退出码与崩溃提示** | 高 | 低 | 进程退出非 0 时在面板红标 + 通知；点击看最近日志尾部 |
| **崩溃自动重启** | 中 | 高 | 对标记为「守护」的条目 watch 退出并按原参数重启（限次防炸） |
| **进程树可视化** | 中 | 高 | `ps --forest` 解析或 pgid 聚合，展示 launch 的子进程（ros2launch_gui 的树是目标形态） |
| **日志持久化** | 中 | 低 | 每次启动输出写 `~/.cache/fast_ros2_launch/logs/<pkg>-<ts>.log`，回看/导出 |
| **运行时长与资源** | 低 | 中 | 面板显示已运行时长；可选 psutil 显示 CPU/内存 |

## D. 工作区与发现增强

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **索引缓存加速** | 高 | 低 | package.xml 指纹（mtime+hash）缓存扫描结果；启动即用（P0 已含） |
| **按依赖过滤** | 中 | 中 | `ros2 pkg xml <pkg>` 或 package.xml 解析 depend 字段，按「依赖了 X 的包」过滤 |
| **launch 预览** | 中 | 中 | 选中 launch 后右侧预览：实体树（引用/参数/节点列表）——describe API 静态加载即可得 |
| **可执行参数提示** | 中 | 中 | 对可执行文件运行 `--help`（带超时）解析参数；缓存结果 |
| **多工作区聚合视图** | 中 | 中 | P0 多工作区基础上加「全部包」扁平视图 + 包源徽标（src/inst） |
| **文档/描述搜索** | 低 | 低 | 搜索框同时匹配包名/描述/launch 文件名的模糊框（fuzzy match） |

## E. 远程与部署

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **SSH 远程工作区** | 高 | 中 | paramiko（cherry-pick ros2_gui_manager SSHConnection L422–531：exec/open_channel(pty)/sftp 浏览/远端 env）；远端 worker 线程复用 QThread 模式 |
| **远端日志流** | 高 | 中 | SSH channel pty 读回 → 本地 SSE/信号 → 面板（rosman SSE 模式可移植，main.py L50–70） |
| **Docker 目标** | 中 | 中 | `docker exec -it` 内执行；容器内 source 路径映射；与本地环境快照逻辑复用 |
| **多设备面板** | 中 | 中 | 配置表：本机/SSH 主机/容器；启动目标选择器；运行面板按设备分组 |
| **部署包同步** | 低 | 高 | rsync 工作区到远端后触发扫描（超出 MVP，列为远期） |

## F. 生态与集成

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **IDE 打开** | 中 | 低 | 右键「在 VSCode/CLion 打开」launch/源码（Ros2_Robot 已做：`_open_in_ide`，launch_manager.py L292–296） |
| **rosbag 一键录制** | 中 | 低 | 「录制」按钮：对运行面板选择话题集生成 `ros2 bag record` 命令执行为守护进程 |
| **Foxglove / rqt 联动** | 中 | 低 | 一键拉起 `ros2 run foxglove_bridge` / rqt（参考 `_run_tool` L1010） |
| **生命周期操作面板** | 中 | 中 | 状态+合法转移菜单：转移表 cherry-pick（ros2launch_gui `lifecycle_transitions` L31–45） |
| **RViz 配置关联** | 低 | 中 | launch 里 detect rviz config 路径，一键打开对应 rviz 视图 |
| **URL/深链协议** | 低 | 低 | `fast-ros2-launch://ws=pkg/launch` 自定义协议，脚本/文档直接唤起指定启动 |

## G. 生成与模板

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **拖块生成 launch** | 中 | 中 | cherry-pick Ros2_Robot LaunchBuilderDialog（块类型、按需 import、Timer 分段渲染，launch_manager.py L556–1202） |
| **参数化模板库** | 中 | 中 | 常用组合（传感器+导航、相机+检测）存为模板；插入时填占位参数 |
| **新建包向导** | 低 | 中 | `ros2 pkg create` 封装 + 默认节点模板（NodeTemplates，ros2_gui_manager L323+） |

## H. 工程化与体验

| 功能 | 价值 | 成本 | 关键技术点 |
|---|---|---|---|
| **插件 API** | 中 | 高 | 启动算子（可执行/launch/脚本/自定义命令）注册表；第三方扩展点（远期） |
| **配置导出/导入** | 中 | 低 | 工作区集合+预设+收藏一键打包 JSON，换机迁移 |
| **深色主题** | 中 | 中 | PySide6 QSS 主题切换（Ros2_Robot theme.py 有整套） |
| **系统托盘** | 低 | 低 | 驻留托盘，全局热键呼出 |
| **多语言** | 低 | 中 | 用 Qt Linguist；至少 en/zh |
| **启动自检向导** | 中 | 低 | 首次运行检测 ROS 发行版/缺包并给安装指引（Ros2_Robot dds_troubleshooter 思路） |

---

## 优先级总览（建议路线）

```
M0:  索引缓存 · 参数解析 · 环境快照 · 进程组管理        （P0 基建）
M1:  GUI 全线 · 参数表单 · 运行面板                      （P0 完整）
M2:  参数预设/记忆 · 组合启动 · 内嵌日志 · 多发行版       （A+B+C 核心）
M3:  SSH 远程 · Docker · 生命周期 · 导出命令              （E 关键项）
远期: 插件 API · 模板库 · 流式树监控
```