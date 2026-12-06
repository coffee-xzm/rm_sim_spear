# 决策记录

> 每条含**结论、理由、落地方式、验收、回退**。回退方式是硬要求——没有回退方案的决策不算决策。

---

## D1 — 单位制:用米

**结论**:物理真源用 **SI 米**。UE 原生工作单位是 cm,两者**只在边界上转换**。

**理由**

- MuJoCo 官方文档明确 **"MuJoCo does not specify basic physical units"**,单位未定义,只要求内部自洽。它不偏向任何单位。
- 但机器人侧的**一切都是 SI**:URDF 长度是米、惯量是 `kg·m²`、IMU 规格是 SI、真机控制器增益是米制整定值。
- `~/spear` 现有 pipeline 用的是 **UE 单位(cm)**,证据是 `pipeline/generate_mujoco_scene.py` 里 `gravity="0 0 -981"`(9.81 m/s² × 100),且整条导出链**零缩放**(UE 的 `Scale3D` 直接写进 MuJoCo mesh `scale`,transform 直接写进 `pos`/`xyaxes`)。这是**导出保真 + 视觉对齐**的合理选择,但它的前提是"没有 URDF、没有执行器、没有显式惯量"——例子里只有重力驱动的自由刚体,质量被约掉,单位不进入可观测量。
- **引入 URDF 后该前提失效**。最阴的一条是惯量:URDF 给 `kg·m²`,放进 cm 长度模型必须 ×10⁴,漏了的话机器人"能动但像疯了",**且不报错**。阻尼/刚度/effort/增益同样含长度幂次。

**落地**

| 位置 | 处理 |
|---|---|
| UE 场景 → MuJoCo 导出 | 全局 ×0.01;`gravity` 改 `-9.81`;mesh 用统一 `scale` 或导出时缩放 |
| MuJoCo → UE 运行时推位姿 | ×100,与位姿同步走**同一条**路径 |
| URDF 加载 | **零转换**,惯量/质量原样 |
| `pos_offset` 类手写常量 | 由 cm 换算为 m(如 `-14.0` → `-0.14`) |
| `--visual-parity-with-unreal` 的 Y 翻转 | 与单位无关,保留 |

**唯一转换层**:所有换算集中在 `sim/math/`(或渲染侧的 `render/sync/`),**禁止散落**。

**验收**:已知物理量交叉验证。1 m 自由落体 ≈0.452 s;单摆 `T = 2π√(L/g)`。数值对上,单位就没混。

**回退**:若发现 UE→MuJoCo 的批量缩放引入了难以定位的几何误差,可退回"cm 为真源",但**必须**同时提供完整的 URDF 换算器(长度 ×100、惯量 ×10⁴、阻尼/刚度/effort 按阶换算)并加一条"惯量一致性"断言。回退成本高,故优先米制。

---

## D2 — 时间真源与帧来源

**结论**:**MuJoCo 的仿真时间是唯一仿真时钟**。每次对外推进产生一个不可变 `FrameCommit`:
`{run_id, commit_id, sim_tick, sim_time_ns, physics_step, state_revision}`。
`sim_tick` 是对外仿真帧编号,`physics_step` 是内部 MuJoCo 子步编号。UE 事务和异步图像回读必须携带该提交点,另行记录 `ue_frame_id`。

**理由**

- 没有唯一时钟,"同帧对齐"就是空话。`rm_sim` 实测过反面案例:`rm_sim_rune` 用墙钟 `FDateTime::UtcNow()` 打帧时间戳,导致不可复现、无法重放、图像与位姿不在同一条时间轴上。
- MuJoCo 在锁步(step)语义下天然给出"冻结的当前时刻"；SPEAR 则通过暂停 UE 游戏世界、事务内单步并恢复暂停来保证渲染状态不会被编辑器交互偷偷推进。

**落地**

- 一个 `TimeSource`:`sim_tick`、`sim_time_ns`、`step`、`advance(n)`、`paused`。**谁都不许用系统时间作为仿真时间。**
  - 唯一的例外形态是**实时模式**（[`architecture.md`](architecture.md) §4.2.1，`tools/run_spear_realtime.py`），而它并不例外：墙钟只用来决定"这一步轮到要做多少次 `mj_step`"（补到"现在"为止），`mj_data.time` 仍然是唯一仿真时钟，提交点的 `sim_time_ns` 仍然来自 MuJoCo。墙钟在这里是**批大小**，不是时间。因此实时跑出来的轨迹与锁步逐位一致，只是提交点的疏密由墙钟决定。
- 每个传感器包引用一个 `FrameCommit`;不要求事务发生在连续 UE 帧,但禁止跨提交点拼接数据。
- ROS2 侧发 `/clock`,消费者用 `use_sim_time:=true`。
- 严格模式启动 UE 游戏世界为 paused 状态,事务内临时解暂停、应用快照、推进目标游戏帧、再暂停;事务用普通 `end_frame()` 收尾。**不用 `end_frame(single_step=True)`**——它把游戏线程阻塞在帧首(早于 Slate 输入与 `GEngine->Tick()`),编辑器会整个窗口冻结,理由与源码位置见 [`architecture.md`](architecture.md) §4.1。UE 应用和编辑器因此保持可交互,但交互不产生新的仿真提交点。

**已知缺口(必须解)**

SPEAR 的 `read_pixels()` **只返回数组,没有帧标识或时间戳**(见 `SpSceneCaptureComponent2D.cpp` 的 `registerFunc("read_pixels", ...)`)。配合 0/1/2 帧的缓冲延迟,"这张图属于哪个 `t`"必须自己绑:

- **方案 A(必须)**:在 `enqueue_copy` 时绑定 `run_id`/`commit_id`/`ue_frame_id`,`read_pixels` 返回图像与元数据。不能只在读取时查询当前时间。`SpearRenderPort` 的 `readback_metadata` 必须返回这三个字段，适配器按 `run_id + commit_id` 查找待配对快照。
- 暂停期间允许编辑器继续渲染,但交互画面不自动冒充新的仿真观测;严格采集只消费带有效 `FrameCommit` 的图像。

**验收**:
- 图 / 位姿 / IMU 可以按 `commit_id` 配对,且 `sim_tick` 单调递增;
- 同一初始状态 + 同一指令序列跑两次,逐字段一致(确定性回放)。

**回退**:若无法绑定 readback 元数据,严格数据集模式暂停交付,不退回墙钟或隐式按数组顺序配对。

---

## D3 — ROS2:标准独立适配层

**结论**:ROS2 只承载**通信**,运行在独立 adapter 进程。不引入 `ros2_control`,不让 ROS2 拥有物理时钟;仿真发布 `/clock`、`/sim/commit` 和带 `sim_time` 的标准消息。图像默认走 SPEAR 共享内存,另提供 `sensor_msgs/Image` 兼容模式。

**理由**

- `~/rm_sim` 的结论是"UE 插件不链 `rclcpp`/`rcl`/`rmw`,直接打 Fast DDS"。**这个选型的前提在本架构里消失了**——SPEAR 的客户端是独立 Python 进程,没有 UE 链接约束,`rclpy` 成本最低、生态最好。所以**不继承**该选型。
- 但继承它的教训(与实现无关):
  - 图像**不上 DDS**(变长序列化最贵;`sensor_msgs/Image` 不带相机位姿,会强制跨通道 join);
  - 订阅侧**单槽 latest 会静默丢样本**,高频 IMU 必须小容量 SPSC 环 + 消费线程 drain;
  - QoS 逐通道显式声明(默认 RELIABLE 匹配一切但会背压);
  - 必须读 `ROS_DOMAIN_ID`;
  - 云台角是**高频关节信号**,帧里只放"曝光时刻的快照",两者不是一回事。

**落地**

- 进出 DDS 的只有**小消息**:`/clock`、`/tf`、`Imu`、`JointState`、`Odometry`、自定义指令。
- 控制和传感器使用标准消息:`rosgraph_msgs/Clock`、`tf2_msgs/TFMessage`、`sensor_msgs/Imu`、`sensor_msgs/JointState`、`nav_msgs/Odometry`;用 `sim_msgs/FrameCommit` 承载提交元数据,领域控制使用版本化自定义 IDL。
- 订阅侧按 `target_tick` 排序,仿真核心按 tick 消费;ROS 线程不直接调用 `mj_step`。

**验收**:**把 ROS2 adapter 整块删掉,核心仿真与 SPEAR 取图照常运行。**

**回退**:若某通道确需低频 latest 语义,可退化为单槽,但**必须显式标注为有损**,且不得作为算法输入。

---

## D4 — 弹丸:独立碰撞查询子系统

**结论**:**ProjectileSubsystem 与 MuJoCo/规则核心解耦**。它可以在 UE 中继续飞行,但只通过数据接口产生 `HitEvent`;UE `QueryOnly` 扫掠球 + 盒状装甲靶代理 + 纯函数环数。命中事件不会直接改变 MuJoCo 状态。

**理由**(完整拆解见 [`projectile.md`](projectile.md))

- `rm_sim_rune` 的弹丸**不是刚体物理仿真**:弹丸与装甲靶两边都是 `CollisionEnabled=QueryOnly`,`UProjectileMovementComponent` 做的是解析式固定步长积分 + **扫掠**,没有质量/接触力/约束求解。所以 UE 在这里是"**碰撞查询服务**",**不违反红线 1**。
- 它比我曾建议的 `mj_ray` 更省:`Hit.OtherComp` **直接给出是哪一块装甲**;扫掠+子步进已调好;环数数学已是纯函数且有单测。
- **扫掠**解决 30 m/s 的 tunneling(`bSweepCollision=true`),子步进(`bForceSubStepping=true`,`MaxSimulationTimeStep=1/120`)保证重力积分精度。

**落地**

- 照搬:通道/profile 对(`RuneProjectile`/`RuneArmor`,均 `QueryOnly`)、17 mm 球、扫掠与子步进参数、盒靶 `(Radius, Radius, Thickness/2)`、一次性命中去重、`RuneHitMath` 及其边界单测、`ComposeShotTransform` 及其单测。
- 改造:40 并发 → **预分配对象池**(不再每帧 spawn/destroy);绿色 → **Unlit+Emissive 材质**(不用点光);初速按真机规格设(原型是 15 m/s,真机 17 mm 一般 ~30 m/s);能从 **SPEAR/Python 侧发射**(做成 Blueprint 由 `spawn_actor` 生成,或加 UFUNCTION 入口)。
- 弹丸的 UE 运动时间与仿真时间分开记录。规则只消费带 `shot_id`、`target_id`、相对命中点、`ue_frame_id` 和关联 `commit_id` 的 `HitEvent`。

**验收**:40 颗/帧无掉帧;扫掠不穿模;环数边界单测全绿(0→10 环、5 mm→9、44→2、50→1、51→无效、镜像靶、NaN)。

**回退**:若 UE 积分无法满足命中精度,将轨迹积分替换为 `sim/ballistics/` 的纯函数,ProjectileSubsystem 接口不变。

---

## D5 — 同步模型:提交点 + run/pause/step

**结论**:**UE 游戏世界在严格模式下暂停,编辑器和 UE 应用仍可交互；每个对外仿真帧必须形成一个明确提交点。** 严格模式使用"暂停 + 事务内解暂停/暂停",**不用 `single_step`**。

**理由**

- SPEAR 的 UE 是实时游戏进程；暂停游戏世界后,应用、编辑器、视口和输入仍然工作。所以可以停在一个仿真提交点查看和编辑场景。**这条只在"暂停 + 普通 `end_frame()`"下成立**：`single_step=True` 阻塞的是游戏线程本身（帧首 `OnBeginFrame`,早于 Slate 与 `GEngine->Tick()`），编辑器会整体冻结。上游论文把两者讲成替代方案（`2607.06701v1.pdf` §3）,没有理由把代价最高的那个再叠加上去。
- 二者的真正区别是:**游戏世界是否推进**、**谁推进 MuJoCo 仿真时间**、以及**渲染帧与仿真时刻是否一一对应**。
- **为什么必须区分**:SPEAR 相机有 0/1/2 帧回读延迟。旧图像不是错误,但必须通过 `commit_id` 证明它对应哪个提交点。

**落地**

```
while running:
    command_batch = commands.for_next_tick()
    for _ in range(N):
        apply_control(command_batch)
        mj_step(model, data)
    mj_forward(model, data)
    commit = make_commit(data)
    with begin_frame(): unpause(); push_snapshot(commit)
    with end_frame(): enqueue_capture(commit); pause()
```

> **迁移状态（2026-10-10）**：`rm_sim_spear/render.py` 与 `tools/run_spear_sim.py` 已改用普通 `end_frame()`；`tools/run_physics_sim.py` 的无头吞吐路径仍保留 `single_step=True`（成本模型建立在该口径上）。`read_pixels()`/缓冲 lag 两处口径还没有逐帧对拍。

采集/严格闭环时使用提交点锁步;手动调场景/看效果时允许 UE 自由渲染。弹丸可在 UE 中继续运行,命中事件按独立子系统协议回传。

**验收**:匀速运动物体的"图像位移"与"回传位姿位移"一致(无系统性偏差)。

**回退**:无——提交点和来源标识是地基。

---

## D6 — 帧来源元数据

见 D2 的"已知缺口"。**结论**:阶段 1 必须在提交/回读链路中绑定 `commit_id` 和 `ue_frame_id`。

**验收**:图像、位姿和 IMU 能按 `commit_id` 无歧义配对。

**回退**:暂停严格采集,禁止按数组顺序猜测帧号或使用墙钟。

---

## D7 — ROS2 环境与进程边界

**结论**:使用系统 **ROS2 Humble 独立 adapter 进程**;SPEAR/MuJoCo 进程不加载 `rclpy`。

**理由(本机实测)**

| 项 | 实测 |
|---|---|
| OS | Ubuntu 22.04 → ROS2 **Humble** |
| ROS2 Humble 的 `rclpy` | 在 `python3.10/dist-packages`,**仅 Python 3.10** |
| SPEAR | `requires-python = "~=3.11"`,当前 `spear-env` 是 3.11.16 |
| 结论 | **ROS2 主流发行版没有一个对应 Python 3.11**(Humble/Iron = 3.10,Jazzy/Rolling = 3.12) |

**落地**
1. ROS2 adapter 使用 Ubuntu 22.04 的系统 Humble。当前实现采用独立 `rclpy` 进程，便于直接复用标准消息和 QoS；`rclpy` 仍不进入 SPEAR/MuJoCo 核心进程。若后续性能测试显示 Python 适配层成为瓶颈，再按相同 envelope 契约替换为 `rclcpp`，不改变核心边界。
2. adapter 与核心之间使用版本化 Unix domain socket 控制协议;大图像默认复用 SPEAR 共享内存。
3. QoS 使用 ROS2 标准 profile: `/clock` 使用 `ClockQoS`,传感器使用 `SensorDataQoS`,动态 `/tf` 使用 `tf2_ros` 动态 profile,静态 `/tf_static` 使用 transient-local,控制指令使用 reliable + keep-last(10)。

**验收**:标准 ROS2 节点能收发时钟、传感器和控制消息;QoS 能与 `ros2 topic echo`/标准消费者匹配;核心进程不依赖 ROS2 Python 版本。

**回退**:暂时关闭 ROS2 adapter,核心仿真仍可单独运行。

---

## D8 — 装甲视觉来自 per-link `ue_asset` 覆盖，运行时不再克隆 `Scene/armor`

**结论**:`armor_link_*` 的视觉由 `ue_overrides.json` 的 per-link `visual_source: ue_asset`
提供（关卡自带的灯条装甲模块），并显式关闭 `scene_bindings.armor`（`"enabled": false`）。
不再走"克隆 `Scene/armor` 整组到四个 link"的老路。

**理由(本机实测)**

| 项 | 实测 |
|---|---|
| URDF 自带装甲 mesh | 只有 `/Engine/EngineMaterials/WorldGridMaterial`，没有材质 → 导入后"装甲板没材质" |
| `Scene/armor` 聚合组 | 组根 `armor_tune_node_4` + 4 个子件的 CAD 调参副本，实际位置在**地板下约 1.7 m** |
| 克隆 vs `"armor": []` 的像素差 | **0 像素**（同物理帧，`max |Δbase_link_x| = 0.000000 cm`）→ 克隆只带来语义错误，没有画面收益 |
| 场景资产覆盖后的像素差 | 942 px（URDF 装甲）→ 2021 px（场景组覆盖）→ 视觉确认真实装甲出现在 link 上 |

**落地**
1. `pipeline/visual_override.py` + `tools/import_urdf_visuals.py --overrides` 解释
   `visual_source` / `ue_asset` / `local_transform`，把资产挂到 link 锚点下并打
   `RMSimRobot=<robot>` + `RMSimLink=<link>` 标签。
2. `pipeline/scene_binding_plan.py` 支持 `"armor": null` 与 `"enabled": false` 关闭该段，
   关闭时**不产生** `no links matched armor.link_regex` 警告（绑定器把警告当致命错误）。
3. 装甲 link 仍是位姿锚点：计划里 13 条 `links` 全部交给位姿同步器，装甲只是锚点的子件。
4. 摆放（用户手摆角度烘焙进子件、父节点保持 URDF 值）见 [`urdf_workflow.md`](urdf_workflow.md)。

**验收**:`--verify-armor-links` 改查导入的装甲子件（`RMSimLink=<link>`）在锚点被扰动后
是否保持固定偏移（它的预检也从"计划必须有 `armor` 条目"改成"必须有 `armor_link_*` link"，
否则新语义下正常计划会被直接拒绝）；`tests/test_scene_binding_plan.py` 锁住 `enabled:false` /
`null` / 键缺失三种语义，以及出厂文件必须展开成 `armor == []` 且装甲 link 仍在 `links` 里。
像素 A/B（同机位、同物理、只差克隆）：`frame_0023` 变化像素 `>32` 为 **0**、`mean|d| = 0.061`；
`fed_poses_cm` 四个 `armor_link_*` 逐位一致；峰值显存 3752 → 3823 MiB（噪声）。

**回退**:`"enabled": true`（或删掉该键）后重新展开计划，即回到克隆路径；克隆时代的代码与
`hide_template` 行为都还在。

---

## D11 — 下位机在环：Renode 跑未修改的 STM32 ELF，产物放 `sil/`

**结论**：sim2real 的边界定在 **bxCAN 帧 + 1 kHz SysTick + 裁判系统串口帧**；固件核心原样跑，仿真器扮演电机、IMU、裁判和场地。产物统一放 [`sil/`](../sil/README.md)，不进入 `rm_sim_spear/` 的 MuJoCo/SPEAR 主链路。

**落地**

- Renode 1.16.1（portable，`tmp/renode/` 或系统安装）执行真实 Cortex-M4 ELF；
  平台描述 [`sil/renode/stm32f4-sil.repl`](../sil/renode/stm32f4-sil.repl) 是上游
  `platforms/cpus/stm32f4.repl` 的子集，版本固定、删掉联网的 `ApplySVD`。
- [`sil/renode/hil_hook.py`](../sil/renode/hil_hook.py) 在 monitor 级 IronPython 里
  做 CAN ↔ 13 字节 TCP 记录；`Emulation.RunFor(dt)` 让固件、外设模型和 plant 按同一个
  虚拟 1 ms 前进。**不引入 `#ifdef SIM`；hook 只转译和记录，不夹限、不超时、不帮忙停车。**
- [`sil/plant/`](../sil/plant) 当前是 M3508 一阶电流→转矩→转速模型（参数未标定）；
  MuJoCo 接管车体后只替换 plant，CAN 帧语义不变。
- 入口：[`sil/tools/run_sil.sh`](../sil/tools/run_sil.sh)；固件模板
  [`sil/firmware/`](../sil/firmware)（当前是 1 kHz CAN demo，真实固件替换 `src/` 后
  同一链路不变）。

**为什么不用源码移植 SIL**：用户固件尚未确认能干净拆成 `core/port`；Renode 直接跑 ELF，
保留启动、中断、看门狗、CAN 滤波器这些寄存器语义。代价是外设模型只能功能级验证，时序
只有实板算数（见下）。

**验收（2026-10-21 实测）**

- `sil/tools/run_sil.sh --duration-ms 1000`：1000 步，`sim_us = 1,000,000`，
  固件 `tx=1000`、`rx=3999`，plant `rx_frames=1000`。
- 同一命令序列跑两次，`plant.csv` 用 `cmp` 逐字节相同。
- 已知坑：4 帧 C620 反馈在同一个 1 ms 前一次性注入会撑爆模拟 bxCAN FIFO0（深度 3），
  现在改为 4 个 250 µs 子步各注入一帧；固件仍是 1 kHz 控制。

**回退**：删除 `sil/` 不影响 MuJoCo/SPEAR 主链路；HIL 阶段把 hook 换成 Renode
SocketCAN bridge（`vcan0` 或 CANable），plant 与验收不变。最坏延迟和抖动只有实板算数，
Renode 结果不能当 HIL 数据。

---

## D12 — 遥控层与后端解耦：操作手意图 / 控制解算 / 执行后端三层

**结论**：操作手输入、控制解算（限幅、符号、自瞄、射速）和执行后端（理想运动学 / Renode
固件）分成三层，之间只传 `RawInput` → `ControlOutput` 两个不可变 dataclass。云台与底盘的
"是什么"写进 `RobotProfile`，不写进代码。落地在 `rm_sim_spear/control/`，入口
[`tools/run_teleop.py`](../tools/run_teleop.py)，细节见 [`teleop.md`](teleop.md)。

**理由**

- 现在的要求是"先接理想的直接控制，之后可以选 Renode"。如果输入处理和执行写在一起，
  换后端就要重写输入；`sil/` 已经证明 CAN 帧语义可以独立于 plant 变化。
- 云台在当前 URDF 里**做不出 yaw**：链是一级 pitch（`link_5`）→ **yaw（`link_6`，导出成了
  fixed）** → 二级 pitch（`link_7`）；两个 revolute 都是 pitch，共线是设计（`q7 = -q5`
  保持炮管方向）。恢复 yaw 关节只需要在 `link_6` 上加一个 hinge
  （`PhysicsOptions(gimbal=GimbalMechanism())`），再把两个 pitch 的范围改到工作行程；
  之后理想后端直接写三个关节角，将来 Renode 后端也能直接驱动同一组关节。
- 世界朝向与车体角度必须分开存：`C` 小陀螺时底盘在转，操作手的瞄准是世界的。
  混成车体角度的表现是"自旋时镜头跟着转"，这是这类实现最常见的错。

**落地**

| 层 | 文件 | 契约 |
|---|---|---|
| 输入 | `control/inputs.py`, `control/bindings.py` | `poll(dt) -> RawInput` |
| 解算 | `control/session.py` + `chassis/gimbal/weapon/autoaim` | `update(RawInput, RobotState) -> ControlOutput` |
| 后端 | `control/backend.py` | `initial_state/read_state/apply/close`（当前 `IdealJointBackend` 直写 q5/q6/q7） |

**验收**

- 离线套件：`tests/test_control_{inputs,chassis,gimbal,session}.py`；无显示、无 UE。
- 脚本化 demo：`tools/run_teleop.py --headless --script tests/data/teleop_demo.json`
  逐 tick 断言 `W/D/C/Q/鼠标/RMB/LMB` 的效果，落 `teleop_trace.csv` + 两张预览图。
- 云台零指令与导出姿态逐位一致；yaw=+90° 时相机光轴指向世界 `+X`（单测钉住）。

**回退**：`rm_sim_spear/control/` 与 `tools/run_teleop.py` 都是新增文件，删掉不影响现有
`run_physics_sim.py` / `run_spear_sim.py`；`PhysicsOptions.gimbal` 默认 `None`，
不传时模型与之前完全一致（`nq=6`、无 yaw 关节）。唯一触及既有链路的是关节阻尼修复
（见 `teleop.md` §6.2），它必须保留（原行为是阻尼被放大 13 倍）。

---

## D13 — SPEAR/UE 冻结为可选渲染后端，主线转 SIL/分析

**结论**：UE/SPEAR **不再作为比赛主线**，冻结功能开发，保留为**可选渲染后端**（只在“必须用 UE 资产/光照出图”的实验里启用）。主线 = **真代码在环**（电控/导航/雷达/视觉 L2a）+ **测量/回放/分析**。判定：核心包不依赖 `spear`；`run_physics_sim.py` 只在明确的图像实验里用。

**理由**

- Arena-1 已覆盖机制/规则/策略沙盘（见 [`arena1_comparison.md`](arena1_comparison.md) 与 D15）；高 ROI 用例（SIL、估计器分析、雷达/导航）都不需要 UE。
- UE 唯一独占的是**照片级图像**与**人在环可视化**，而这两个恰好是 ROI 最低、债最重的用例（8 GiB、1.8 GB 内容、UE 5.8 钉死、cook/pak、cvar 考古）。
- 核心包本来就没有 `import spear`：`rm_sim_spear/` 内 0 处，只有 4 个工具脚本 import；`SpearRenderPort` 是鸭子类型。**解耦成本集中在入口脚本，不在核心。**

**落地**

- 冻结：不再新增 cvar/内容/UE 功能；`render_budget.md`/`rendering.md` 归档为参考，不作为日常入口。
- `rm_sim_spear/backends/spear/` 收纳 `SpearRenderPort`、`spear_metadata`、`spear_scene_binding`、`skeletal_robot`、`view_pose`；核心只保留 `RenderPort` / `MemoryRenderer`。
- `tools/run_physics_sim.py` 改为 `--backend headless|spear`，默认 headless；UE 相关代码惰性 import。
- 加 **import guard** 测试：`import rm_sim_spear` 不得把 `spear` 带进 `sys.modules`；CI 在无 spear/UE 环境跑核心套件。
- 文档：`agents.user.md` 只留“可选后端”的运行说明；细节留在归档文档。

**验收**

- 无 spear 环境 `python -c "import rm_sim_spear"` 通过；核心单测全绿；CI 无 UE 也能跑。
- `run_physics_sim.py --backend headless` 能跑通一个场景（无图）。
- 连续 3 个月无新增 UE 功能提交（除非触发解冻）。

**回退 / 解冻触发**

- 触发：① 某个视觉/时序 bug 只能在图像回路复现；② 明确的演示/答辩/赞助需求；③ L2b 方案获批且有预算。
- 解冻：恢复 `backends/spear`，不改核心契约；成本低，不丢数据。

---

## D14 — 渲染与物理分离：Godot 只做渲染，MuJoCo 做物理权威

**结论**：**Godot 4.x 只做渲染/可视化后端；MuJoCo 是需要物理时的唯一真源。** Godot 物理不用于机器人动力学；同一时刻只允许一个物理权威。没有物理需求的场景（导航/视觉/决策原型）用运动学 plant，不必引入 MuJoCo。

**理由**

- Godot 轻、MIT、物理相机、glTF、文本场景，适合 8 GiB 与批量渲染；短板是 GI/阴影/原生 AOV。
- MuJoCo 的接触/摩擦/执行器/IMU/URDF 是机器人级；Godot 物理是游戏物理，轮足/坡道/打滑会非常难调。
- 两套物理同时推进会产生“两个世界”，违反 D2 与红线 3。

**落地**

- `RenderBackend` 契约：`load_scene` / `apply_snapshot` / `render` / `read` / `close`；核心仍只认 `FrameCommit`/`Snapshot`/`Capture`。
- Godot 通过 WebSocket/TCP 只接收**位姿 + 事件**并渲染；**不写世界状态、不拥有规则、不做碰撞判定**。
- MuJoCo 固定步推进；Godot 按帧插值；时间戳全部来自 sim clock。
- 无 MuJoCo 时：运动学 plant + 传感器模型；Godot 可选；headless 必须能跑。
- 场景/相机参数单一来源（`lens.py`/场景 YAML）；Godot 不复制一份。

**验收**

- 同一场景在 headless 与 Godot 下的 truth trace 一致（Godot 只影响画面）。
- 关掉 Godot 不影响仿真结果；CI 不依赖 Godot。
- 代码中不存在两套物理同时 `step` 的路径。

**回退**：Godot 不可用时 headless 仍可跑；若某个问题必须用 Godot 物理，开**独立模式**，不与 MuJoCo 混用，并在文档里标明“非工程真值”。

---

## D15 — Arena-1 只消费、不 fork

**结论**：Arena-1 作为**外部世界/对手/裁判/评估源**：固定版本、只读消费、不 fork、不 vendor。它缺的规则（雷达/飞镖/自适应装甲）优先**上游贡献**或薄外挂，不为它重写物理/传感器。

**理由**

- 它已覆盖 2027 规则/地图/对手/控制度/经济/回放，是宏观评估的好基座；但明确没有传感器、真代码、雷达，且 10 Hz/200 ms 不是训练环境。
- fork 成本高：`rulebook.rs` 115 KB、`season2027.rs` 107 KB、`physics.rs` 105 KB；非商业许可；产品级维护面。

**落地**

- 固定 commit + `rules.json` 哈希；headless/replay 解析成轨迹/事件/对手池；宏观评估用它。
- 需要雷达等规则时：先评估上游贡献；否则在**本地薄层**实现 P/易伤/通信，不改其引擎。
- 不把 Arena-1 与本地 SIL 混成一个仓库；不复制其源码。

**验收**

- 我们的流水线能消费 Arena-1 输出而不依赖其源码；版本/哈希可追溯；升级可复现。
- 仓库内无 Rust fork；若需规则扩展，先有上游 PR 或本地薄层的明确边界。

**回退**：若缺失机制阻塞评估，先上游贡献；不行再做外挂；最后才考虑 fork（需重新评估许可与维护）。

---

## D16 — 分析优先：测量级 GT + PnP/EKF 三路对比

**结论**：保留“精确分析”的原始动机，但工具是**测量/回放/蒙特卡洛**，不是重仿真。PnP/EKF 做三路对比：① PnP + 固定 R；② PnP + 实测协方差 + 鲁棒门控；③ 紧耦合。指标：NEES、ATE、位姿/重投影误差；数据来自真机台架 + 日志。

**理由**

- PnP 的“噪声大”来自几何条件、像素噪声、模型误差、时间同步、运动模糊；重仿真的噪声模型正是待研究对象，用仿真分析是循环论证。
- 实机快速迭代只能给结果，不能给归因；需要测量级 GT 和确定性回放。

**落地**

- 详见 [`analysis_plan.md`](analysis_plan.md)：误差分解表、三路实验、数据采集、判据。
- `tools/` 增加蒙特卡洛 PnP 协方差脚本、数据回放与指标；台架/标定板采集真值。
- 最后用真机闭环 A/B（命中率/锁定/抖动）确认。

**验收**

- 能定量分解误差来源（几何/像素/时延/模型）；三路在同一份数据上对比；给出估计器选择依据。
- 结论能解释“为什么换紧耦合”，而不只是“换了以后感觉好了”。

**回退**：若紧耦合不占优，保留 PnP + 协方差（更简单）；若数据不足，先补采集；不因“已经上了紧耦合”而拒绝回退。

---

## 待定项(Open)

| # | 待定 | 影响 |
|---|---|---|
| O1 | 目标帧率与分辨率预算(渲染帧率 vs 物理频率的比值 N) | 决定同步、带宽、算力 |
| O2 | 弹丸初速/是否受重力(按真机规格) | 弹道常数 |
| O3 | 机器人 URDF 的来源与网格格式(OBJ/STL/DAE → MuJoCo 只吃 OBJ/STL) | URDF 流水线 |
| O4 | 是否要"下位机在环"(虚拟串口/CAN 回环) | 已决：见 D11（`sil/`，Renode + CAN hook） |
| O5 | 多机器人命名空间与场景描述格式 | 阶段 7 |
| O6 | 资产许可(RM 场地/机器人模型的版权) | 发布合规 |
| O7 | Godot 版本与安装方式（4.6/4.7；编辑器 / headless） | M0 启动 |
| O8 | docs 单一事实源与 `godot-sil` worktree 的同步方式 | 文档一致性（见 `wip_godot_env.md`） |
