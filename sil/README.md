# SIL：STM32 固件在 Renode 上跑，仿真器扮演电机与场地

> 目标：**同一份 STM32F4/F7 固件、同一套 CAN 帧语义、同一个 1 kHz 节拍**；仿真只替换“电机转起来会怎样”和“场地/裁判系统怎么响应”。
>
> 相关：[`../docs/decisions.md`](../docs/decisions.md)（D11 记录这条边界）、[`../docs/architecture.md`](../docs/architecture.md)（MuJoCo 是物理真源）、[`../docs/projectile.md`](../docs/projectile.md)（场地命中）。

---

## 1. 这条链路在做什么

```
┌──────────────────────────────────────────────────────────────┐
│ sil/firmware/  （你的固件；当前是 STM32F4 CAN demo）          │
│   main.c   1 kHz 控制循环，0x200 发四路电流，收 0x201..0x204  │
│   无 HAL、无 #ifdef SIM，外设只碰寄存器                        │
└───────────────┬──────────────────────────────────────────────┘
                │ bxCAN 寄存器
┌───────────────▼──────────────────────────────────────────────┐
│ Renode 1.16.1：真实 Cortex-M4 ELF + 外设模型                  │
│   sil/renode/hil_hook.py                                     │
│     CAN 帧  ↔ 13 字节 TCP 记录                                │
│     RUN dt  →  Emulation.RunFor(dt)                          │
└───────────────┬──────────────────────────────────────────────┘
                │ 127.0.0.1:3600（13 字节记录，双向）
┌───────────────▼──────────────────────────────────────────────┐
│ sil/plant/renode_plant.py                                     │
│   M3508 电流 → 转矩 → 转速 → 编码器                           │
│   每个 1 ms：先发 4 帧反馈，再 RUN 1 ms，最后收本步固件发的帧  │
└──────────────────────────────────────────────────────────────┘
```

**为什么把 `RUN` 放在 hook 里**：Renode 默认按指令数自由跑，1 kHz 固件与墙钟上的 plant 没有任何对齐。hook 直接调用 `Emulation.RunFor(1 ms)`，固件、外设模型、plant 三者按**同一个虚拟 1 ms**推进；同一输入跑两次，plant CSV 应逐行一致。

**固件不知道自己在仿真里**：没有 `#ifdef SIM`，没有“检测到模拟就跳过”的分支；CAN 位时序、波特率、GPIO 复用都照真机写。hook 只做翻译和记录，不夹限、不超时、不帮忙停车——安全必须由固件证明。

---

## 2. 目录

| 路径 | 内容 |
|---|---|
| `firmware/` | 可替换的 STM32F4 裸机 demo：SysTick 1 kHz、USART2 日志、CAN1 1 Mbit/s、C620 帧。**你的真实固件放这里，替换 `src/` 与 `Makefile` 即可**。 |
| `renode/stm32f4-sil.repl` | 固定版本的 STM32F4 平台子集（CPU/SRAM/FLASH/CAN1/USART2/GPIO/RCC/NVIC）。 |
| `renode/hil_hook.py` | monitor 级 IronPython：CAN ↔ TCP，`Emulation.RunFor()` 锁步。 |
| `renode/sil.resc` | 建机器、加载 ELF、挂 hook。 |
| `plant/` | C620 编解码、M3508 一阶模型、锁步 plant、CSV 日志。 |
| `tools/run_sil.sh` | 一条命令：编译固件 → 起 Renode → 跑 plant。 |
| `tools/fetch_renode.sh` | 下载固定版本 Renode 到 `tmp/renode/`。 |
| `tests/` | 纯离线单测（不需要 Renode/GPU）。 |

产物落 `sil/out/`（已 gitignore）：`renode.log`、`usart2.txt`、`plant.csv`。

---

## 3. 快速开始

### 3.1 依赖

- `arm-none-eabi-gcc`（本机已有 10.3.1）；
- Python 3.10+（只用标准库）；
- Renode 1.16.1。可以装系统包，也可以用 portable：

```bash
sil/tools/fetch_renode.sh
export RENODE_BIN="$PWD/tmp/renode/renode"
```

`tmp/` 已在仓库 `.gitignore` 里；不要提交 Renode 二进制。钩子依赖
`Emulation.RunFor()`，版本不要浮动。

### 3.2 跑

```bash
# 编译 + Renode + 3 秒锁步闭环
sil/tools/run_sil.sh --duration-ms 3000

# 只看模型，不启 Renode
sil/tools/run_sil.sh --offline --duration-ms 1000

# 离线单测
PYTHONPATH=sil python3 -m unittest discover -s sil/tests -v
```

看结果：

```bash
head -3 sil/out/plant.csv
tail -3 sil/out/plant.csv
tail -20 sil/out/usart2.txt
```

`plant.csv` 每行一个 1 ms 提交点，列包括 `sim_us`、四路命令、RPM、反馈电流、编码器角度、本步收到的固件帧数。

### 3.3 替换成你的固件

1. 把真实固件放到 `sil/firmware/`（或建 `sil/firmware/real/`，改 `Makefile` 的 `SOURCES`）。
2. 保留 `linker.ld` 与 `startup.c`，或者换成你工程自己的启动文件；只要 ELF 的入口是 `Reset_Handler`、向量表在 `0x08000000`。
3. 在 `sil/renode/stm32f4-sil.repl` 里补齐它用到的外设。上游完整平台在
   [`platforms/cpus/stm32f4.repl`](https://github.com/renode/renode/blob/master/platforms/cpus/stm32f4.repl)；
   **vendor 一份、删掉文件末尾的 `ApplySVD` 行**，不要 `using` 在线版本。
4. 先只验证“固件能启动、CAN 帧能出来”：`sil/tools/run_sil.sh --duration-ms 200`，看 `usart2.txt` 和 `renode.log`。
5. 再把 plant 的 `M3508Params` 换成台架辨识值——默认参数只是量级正确，不是标定值。

> 如果你的固件是 FreeRTOS：把 `startup.c` 里的 SysTick 接管交给 RTOS，Renode 的 NVIC/SysTick 模型可以跑；但先确认 `RunFor(1 ms)` 不会让 RTOS 的 tick 丢失。参考 `isaac-sim-study` 的 FreeRTOS 版本。

---

## 4. 锁步协议（13 字节记录）

```
u32 id | u8 len | u8[8] data      // little-endian
```

| id | 方向 | 含义 |
|---|---|---|
| `< 0xFFFF0000` | 双向 | CAN 标准帧，`id` 为 11 位 CAN ID，`len` 为 DLC |
| `0xFFFF0010` | plant → Renode | `RUN`，`data[0:4]` = `dt_us` |
| `0xFFFF00AC` | Renode → plant | 每注入一帧回一个 ACK（plant 忽略） |
| `0xFFFF00AD` | Renode → plant | 本步结束，`data[0:8]` = Renode 虚拟时间（µs） |

plant 的每一步：

1. 把 4 帧 `0x201..0x204` 反馈发给 Renode；
2. 发 `RUN 1000`；
3. Renode 注入反馈，跑 1 ms 虚拟时间，固件在本步发出 `0x200`；
4. Renode 把 `0x200` 回给 plant，plant 用它作为**下一步**的电流命令。

所以固件看到的反馈是“本步开始”，命令生效在“下一步”——**一拍的 CAN 延迟**，与真机 1 kHz 总线同形。要改控制周期，改 `--dt-us` 和固件 SysTick 两处，保持一致。

---

## 5. 验收（当前阶段）

| 项 | 判据 | 现状 |
|---|---|---|
| 固件编译 | `make -C sil/firmware` 通过，`text` 约 1.4 KB | ✅ |
| 离线单测 | 14 个 C620/M3508/协议测试全绿 | ✅ |
| Renode 启动 | `sil.resc` 加载 ELF、hook 监听 3600 | ✅ |
| 锁步 | `plant.csv` 的 `sim_us` 严格按 1000 µs 递增 | ✅ 1000 步 = 1,000,000 µs |
| CAN 语义 | 固件 `tx` 增长；plant 解出 4 路命令 | ✅ 固件 `tx=1000`、`rx=3999` |
| 确定性 | 同一命令序列跑两次，CSV 逐行一致 | ✅ `cmp` 逐字节相同 |
| 安全 | 桥接不夹限、不超时；固件自己负责 | 设计约束 |

### 实测（2026-10-21）

```text
$ sil/tools/run_sil.sh --duration-ms 1000
{"event": "sil_plant_summary", "steps": 1000, "sim_us": 1000000,
 "rx_frames": 1000, "final": {"cmd": [8000,...], "rpm": [477,...]}}
```

- 固件侧：`t=1000 cmd=8000 tx=1000 rx=3999 rpm=477,477,477,477`（`sil/out/usart2.txt`）。
- 两次跑 `plant.csv` 用 `cmp` 比较逐字节相同。
- **踩到的坑**：把 4 帧反馈（`0x201..0x204`）在同一个 1 ms 之前一次性注入，会撑爆
  模拟 bxCAN 的 FIFO0（深度 3），固件只收到 3 帧且 0x201 经常丢，表现为
  `rpm0=0`、`rx ≈ 3×steps`。现在的做法是 4 个 250 µs 子步各注入一帧；
  固件仍然是 1 kHz 控制，只是反馈相位被错开。改 `dt_us` 时这个子步逻辑要一起看。

---

## 6. 已知边界（别把它当 HIL）

- **时序只有实板算数。** Renode 的虚拟时间由指令数换算，中断延迟、总线仲裁、DMA 竞争都不是实测值；看门狗重启、CAN 滤波器、I2C 时序这些“寄存器语义”能验，最坏延迟不能。
- **外设模型是功能级，不是电气级。** 你依赖的每个寄存器都要自己验“写进去读得回来 + 行为对”。参考 [`isaac-sim-study/docs/hil/36`](https://github.com/wicanr2/isaac-sim-study/blob/main/docs/hil/36-stm32-firmware-on-renode/README.md) 的逐项表：CAN 的 `FMR.CAN2SB`、`STM32_Timer` 的 encoder mode、I2C 的 STOP 处理都踩过坑。
- **plant 是模型，不是 MuJoCo。** 当前 M3508 是一阶电流→转矩→转速，没有轮胎滑移、没有车体动力学、没有场地接触。下一步把 `plant/` 换成 MuJoCo 的力矩执行器，CAN 帧语义不变。
- **场地交互还没接。** 裁判帧、热量/功率、命中事件是下一步；协议表可参考 [`rm-proto`](https://github.com/Salfa-04/rm-proto)（`0x0001` 1 Hz、`0x0201/0x0202` 10 Hz、`0x0101` 1 Hz 等）。
- **不要用 `single_step`。** 这是 Renode，不是 SPEAR；这里的锁步是 `Emulation.RunFor(dt)`，不是 UE 的帧事务。

---

## 7. 下一步（按顺序）

1. **确定性**：同一 `--duration-ms` 跑两次，`diff` 两份 `plant.csv`；不一致就先修，不要加新东西。
2. **台架参数**：用真机阶跃/自由减速日志辨识 `M3508Params`，把 `kt`、粘滞、库仑、惯量写进 `sil/plant/m3508.py` 的默认值或单独 JSON。
3. **四轮 + 车体**：把 4 个 M3508 的输出接到 MuJoCo 的 4 个 wheel joint（`rm_sim_spear` 已有 URDF→MJCF 流水线），plant 从“单电机”升级为“4 电机 + 车体”；CAN 帧语义不变。
4. **裁判/场地**：加一个 `sil/field/referee.py`，按真机频率和 CMD_ID 发帧；命中事件来自 `rm_sim_spear/projectile.py` 或 MuJoCo contact，不直接调固件。
5. **HIL**：把 Renode 换成真实 STM32，hook 换成 SocketCAN（`vcan0` 或 CANable），plant 不变；这时才开始量最坏延迟和抖动。

---

## 8. 参考

- [`isaac-sim-study/examples/hil-stm32`](https://github.com/wicanr2/isaac-sim-study/tree/main/examples/hil-stm32)：最接近本目录的完整实现（Renode + CAN + plant + 验收 + 负对照）。
- [ArduPilot Renode MCU Emulation](https://ardupilot.org/dev/docs/renode-emulation.html)：未修改 `.elf` 的工业级做法。
- [Renode CAN integration](https://renode.readthedocs.io/en/latest/host-integration/can.html)：SocketCAN bridge（HIL 阶段用）。
- [`rm-proto`](https://github.com/Salfa-04/rm-proto)：RoboMaster 裁判系统/视觉链路协议表。
