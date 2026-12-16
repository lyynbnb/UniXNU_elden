# UniXNU elden (Lenovo Legion Y700 Gen 4 / TB322FC / SM8750P)

**Lenovo Legion Y700 Gen 4 (`TB322FC`, Qualcomm Snapdragon 8 Elite `SM8750P`, Adreno 830)** 的 UniXNU 移植适配源码仓，目标系统 **iPadOS 17.7.11 (`21H461`)**。

> **权威机器可读移植记录**：[porting.toml](porting.toml)（已通过官方 `UniXNU/scripts/porting-record.py check` 校验）与 [board.toml](board.toml)。

---

## 当前实机已验状态（2026-12-16，`main @ d18e7f4` + `[H18d]-110g`）

| 子系统 | 状态 | 实机已验事实 | 当前边界 / 待完善 |
| --- | --- | --- | --- |
| **CPU / SMP / 调度** | `device-verified` | 8 核 SM8750P（2× Oryon-L + 6× Oryon-M）+ GICv3 + SCMI PERF 调频 + Gunyah Early Watchdog | 深度休眠 `s2idle` / PSCI parking 持续优化中 |
| **内存与 SMMU** | `device-verified` | **13.822 GiB** 可用 RAM + apps SMMU 共享 bank（Wi-Fi / Sensor / DPU / BT DMA），`0 SMMU_FAULT` | 持续优化内存压测与压缩器策略 |
| **存储与持久 Data** | `device-verified` | UFS 4.0 32-slot 直通 DMA + auto-Hibern8 + **`C3-05` 110.00 GiB 持久 APFS Data**（设置实显 `118 GB / 116.63 GB Available`，0 改 GPT，KeyStore `32/32 result=0`，`0 ENOSPC`） | 保留 2 GiB 无损回滚备份，Stock Android 绿锁丝毫无损 |
| **显示与背光** | `device-verified` | `1904×3040` Bonded Dual-DSI + DSC、DPU-3 零拷贝直扫（**120 Hz / 165 Hz**，`underrun=0x0`）、AW99706 背光、Night Shift PCC v6、`elden-dpu-panel-off=0u` 零灰屏 | 横屏翻页/亮屏瞬闪 90° 拉伸与小组件四角漏色排查中 |
| **触控 / 手写笔 / 传感器** | `device-verified` | NT36536 SPI-DMA **360 Hz** 多点触控 + DT2W 双击唤醒 + Lenovo Tab Pen Plus (`AP501U`) Apple Pencil 80B 单数字化仪模式（120 Hz 实测 `sent=4815 failures=0`）+ TDK ICM4x6xa 陀螺仪/加速度计四向自动旋转 | 165 Hz 下主动笔扫描窗口与 VBlank 存在硬件时序耦合（用笔选 120 Hz） |
| **GPU (`Adreno 830`)** | `device-verified` | **全球首个 A830 (`0x44050001`) 纯 `NativeAdrenoMetalV2` (`W51-S19c`)** + 14 档 1100 MHz OPP + IFPC P2 + **WebGL (`get.webgl.org`) 旋转立方体 PASS**（`0 wrc=-`）+ opt-in A830 12 MiB GMEM Phase 2A | 横屏 90° 拉伸帧与小组件四角漏色持续攻关中 |
| **Wi-Fi (`WCN7861`)** | `device-verified` | VHT 80 MHz + WPA3-SAE + Deep PS + ADDBA/REO (`ba_win=64`)，SpeedTest 实测 **433–496 Mbps 下载 / 222–225 Mbps 上传**（日志峰值 537 Mbps），顶栏信号满格（`IOC_LQM_SUMMARY 386`） | — |
| **蓝牙 (`WCN7861`)** | `device-verified` | SE-DMA + QUP2 + `DiscoverySource`/`RegistrySource` 管线；**HUAWEI FreeArc 蓝牙配对与 A2DP 音乐播放 PASS**（`elden-audiomxd=1 elden-audio=0`，物理音量键控蓝牙音量、顶栏显耳机+电量）+ AP501U BLE 配对 | 新 110G 盘首启 `bluetoothd` 过 `0x2035` 偶发一次 `GUARD why=5` 待复测 |
| **音频 / 马达** | `implemented` (安全锁死) | 蓝牙 A2DP 音频已通；内放双 `AW88461` 功放与双 `AW86937` 线性马达严格锁定 **`elden-audio=0` / `max_gain=0/0`** | 须经用户签批衰减保护规范后方可监护解锁 |
| **蜂窝 / NFC / GPS** | `not-applicable` | `elden.fdt` + `modem_a.bin` 实证 `TB322FC` 为纯 Wi-Fi 平板：**无基带/无 NFC/无硬件 GNSS** | 永久不适用 |
| **电源与双 Type-C** | `device-verified` | PMK8550 / ADSP GLINK 电池健康 UI、连接器温度监测、默认只读双口策略（`efcc=0 writes=0`） | 短边 9V PD `efcc=1` 监护长烤待测 |
| **视频硬解 (`Iris VPU 3.5`)** | `implemented` | `EldenVideoGate` + `vpu35_4v.mbn` 离线审计就绪，默认关闭 `elden-video=0` | 节后开启硬解与 VideoToolbox 桥接 |

---

## 构建与文档入口

- **新克隆构建入口**：[docs/CLEAN-BUILD.md](docs/CLEAN-BUILD.md)（`tools/build_clean.py` 支持独立源码构建；需自备原始 `21H461` iPadOS、`TB322FC` 固件与声明的工具链/签名输入）
- **移植状态与规范**：
  - [porting.toml](porting.toml) — UniXNU 官方格式设备移植记录（`schema_version = 1`）
  - [board.toml](board.toml) — 板级配置定义（`schema_version = 2`）
  - [docs/CURRENT-STATUS.md](docs/CURRENT-STATUS.md) — 当前实测状态与边界
  - [docs/REPRODUCIBILITY.md](docs/REPRODUCIBILITY.md) — 源码复现与构建验证
  - [docs/PLAN.md](docs/PLAN.md) — 下一阶段计划
  - [docs/GPU-GOAL-STATUS.md](docs/GPU-GOAL-STATUS.md) / [docs/GPU-BUILD.md](docs/GPU-BUILD.md) — Adreno 830 GPU 构建与集成说明
  - [docs/MAINTENANCE.md](docs/MAINTENANCE.md) — 目录维护与参考仓同步
  - [docs/archive/README.md](docs/archive/README.md) — 历史文档索引

---

## 安全红线与合规边界

1. **禁止提交受限二进制**：原始 iPadOS / 固件、签名密钥、设备备份与二进制派生载荷头绝不提交到本仓。
2. **绿锁与刷机红线**：仅操作 `boot_a`；AVB rollback floor 永久保持 `1738713600@footer0`；每次写入须经 `tools/device/flash_verified_boot.py` 做身份、电量、签名与全像 SHA-256 回读校验，测后恢复原厂 Stock Android 绿锁。
3. **硬件保护硬锁**：保持 `elden-dpu-panel-off=0u`（零灰屏）、`elden-audio=0` / `max_gain=0/0`（扬声器与线性马达安全锁定）、`efcc=0 writes=0`（严禁绕过原厂双口电气与温控约束）。
