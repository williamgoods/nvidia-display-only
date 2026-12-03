# nvidia-display-only

实验性的 macOS 输出驱动：AMD GPU 渲染应用和桌面，NVIDIA Copy Engine 将驱动自有快照
复制到私有显存，再由 NVIDIA 显示引擎从 HDMI/DisplayPort 扫描输出。

本仓库从 0.1.5 的出图源码快照继续开发，当前 NVIDIA 源码版本为 0.1.12（诊断候选）；不是上游 Pull Request，也不是通用安装包。
`NootedRed/` 是独立保留许可证的 AMD 源码目录；联合版本由 `joint-build.json` 关联。
源代码、测试和 Nix 构建入口保留；本机日志、恢复备份、安装回执、固件、SDK 和二进制未上传。

## 当前状态

0.1.5 已在一台 Intel 架构 macOS 15 主机上冷启动出图，外屏 2560×1440、约 144 Hz，
HiDPI 逻辑尺寸 1280×720。三个私有目标的整帧 GPU 上传/回读自检通过，桌面事务持续提交。

仍是实验版：

- 0.1.6 已补齐传统 Gamma 接口和 SDR 桌面 post-gamma 事务的真实输出 LUT 路径，
  主机测试和 Nix 构建通过；已在同一台主机安装，用户重启后确认可用。
  这是单机使用反馈，不替代颜色曲线测量、完整颜色功能或长期稳定性验收。
- 0.1.7 是调度优化试验：完成轮询显式运行在输出工作线程，待处理帧直接唤醒，
  增加抽样迟到日志和全量计数。已完成本机安装和用户手动重启，一次采样核对了加载身份及持续事务。
  没有取消真实完成检查；不同负载的采样不能证明已解决高 CPU 卡顿。
- 0.1.8 增加四类 RM/KMS 主机调用计时、每帧轮询／耗时汇总和全量计数，已安装并经用户重启采样。
  慢调用和失败尝试记录，重复查询抽样；没有改变轮询间隔、真实完成检查或故障隔离。
- 0.1.9 补充同步翻转内 NVKMS yield、CPU 源表面锁和真实 VBL 回调交付的边界诊断。
  保留原来的一毫秒休眠；固定上游输入不变，仅对生成的构建副本插入诊断。
  主机回归与构建通过；经用户授权安装并手动重启采样，已确认加载身份和同步 flip 内 yield。
  采样仍有 CE 完成观测长尾及帧合并，没有长期稳定性或性能改善结论。
- 自然桌面采样仍有待提交帧合并和完成观测长尾；日志丢失与驱动帧处理计数必须分开解释。
- 0.1.10 继续拆分 CE 长尾：复用原提交／轮询得到的真实 work ID 和完成进度，
  最多每秒只读一次 PCIe Link Status，分别记录可用性和读取耗时；主机回归、构建和离线缓存核对通过，
  已经用户授权安装并手动重启采样，确认加载身份和诊断有效，用户仍感到偶尔轻微不顺。
  邻近链路状态采样的 CE 耗时与速率编码强相关，尚无受控因果对照或实机开销验收。
  没有新增 GPU 完成查询、强制频率或修改链路控制，不能据此宣称卡顿已修复。
- 启动时仍有旧式 scanout 初始化告警；热插拔、DPMS、睡眠唤醒和长期稳定性未完整验证。
- 0.1.11 / NootedRed 1.0.1 建立统一源码、联合构建身份和采样前后 AMD 状态记录。
  统一 Nix 构建、两边主机回归、root 离线依赖及缓存检查通过，已授权安装，后续采集确认联合加载身份。
  这是后续性能对照的联合基线；本轮未启用性能请求或改变源同步，没有性能改善结论。
- 0.1.12 是事务、快照排队／合并、先前 flip 等待和 capture 门锁路径诊断候选。
  主机回归和联合 Nix 构建通过；当前源码与冻结构建副本、产物哈希已核对。
  经用户授权已从 0.1.11 完成联合磁盘安装，root 离线依赖、正式缓存及双域双备份／恢复检查通过；
  用户手动重启后，2026-12-03 的采集已核对 native 0.1.12、NootedRed 1.0.1 及配对加载身份。
  普通链路采样仍为每秒一次；日志开启且观测到慢 CE 时可触发额外只读采样，所有读取至少相隔 500 ms，
  记录实际采样年龄。源同步、合并策略和真实完成／退役规则未改变；尚无实机开销或性能改善结论。
- 首版只面向一台外接显示器、BGRA8 SDR、macOS 15 / Darwin 24 x86_64；不提供 NVIDIA
  应用 Metal/OpenGL/Vulkan 渲染设备、HDR/VRR、音频、视频编解码或笔记本背光。

提交返回不代表物理扫描完成；主机观测 DMA 等待不代表纯 GPU 执行时间，也不是输入到显示延迟。
详细的非敏感进度说明见 [docs/STATUS.md](docs/STATUS.md)。
颜色实现、版本限制、诊断字段和实机验收要求见 [docs/GAMMA.md](docs/GAMMA.md)。
调度改动、日志抽样限制和高负载对照要求见 [docs/SCHEDULING.md](docs/SCHEDULING.md)。
调用／每帧诊断的字段、结果域和开销限制见 [docs/CALL-TIMING.md](docs/CALL-TIMING.md)。
源同步、yield 和 VBL 诊断的关联方式及限制见 [docs/BOUNDARY-TIMING.md](docs/BOUNDARY-TIMING.md)。
CE 进度与低频链路状态的语义和限制见 [docs/CE-PROGRESS.md](docs/CE-PROGRESS.md)。

新增诊断的身份、采样预算和测量盲区见 [docs/PIPELINE-DIAGNOSTICS.md](docs/PIPELINE-DIAGNOSTICS.md)。

## Nix 构建

Nix 固定 Bash、Python、Git、Make 和其它构建工具依赖，锁定信息在 `flake.lock`。
Nix app **调用本机 Apple CLT 的 xcrun/Clang 和 Kernel.framework 头文件**；它不是一个
无宿主依赖的纯 `nix build` 内核驱动。`nix build .#build` 构建的是启动器，实际驱动由
`nix run .#build` 在明确指定的新输出目录编译。Apple SDK 不由本仓库再分发。

native core 提取器、私有显示头文件及 RM 构建脚本仍使用上游基础。
所需源文件已从本地固定提交 `40336497f31bc7a1b03e3df1709747932e93b140` 提取到 `upstream/`，
每个文件的 SHA-256 固定在 `upstream/inputs.json`；构建前验证完整文件集、哈希并拒绝符号链接。
该提交目前无法从公开地址获取，因此不让构建依赖一个无法克隆的引用；未导入旧 Git 历史。

```sh
git clone https://github.com/williamgoods/nvidia-display-only.git
cd nvidia-display-only

nix run .#doctor
nix run .#verify
```

需要已移植的 NVIDIA 620.70.06 RM/NVKMS 基础。若已有匹配的 Darwin 静态库：

```sh
nix run .#build -- --ogkm /path/to/ogkm-620.70.06 --out ./out/native-0.1.12
```

从一份全新的、未经修改的 NVIDIA 620.70.06 源码准备基础：

```sh
nix run .#foundation -- --pristine /path/to/pristine-ogkm-620.70.06 --out ./out/foundation
nix run .#build -- --ogkm ./out/foundation/ogkm-620.70.06 --out ./out/native-0.1.12
```

基础构建应用上游补丁并重建 Darwin NVKMS，移除 Linux 专用的外部 return thunk ABI。
如果已有旧 Darwin 基础、但尚未生成 `NVDarwin_x86_64/libnvkms.a`：

```sh
nix run .#rebuild-kms -- --foundation /path/to/foundation
```

也可以 `nix develop`，使用 `nvd-doctor`、`nvd-verify`、`nvd-build`、`nvd-foundation`。
这些入口拒绝覆盖已有输出，检查固定基础输入，没有安装、驱动加载/卸载或重启操作。
完整的首次基础构建依赖 NVIDIA 源码及 Apple 工具；未随本源码快照分发固件或静态库。

## AMD / NVIDIA 联合 Nix 构建

NootedRed 源码位于本仓库 `NootedRed/`，上游提交及外部输入哈希记录在
`NootedRed/UPSTREAM.json`。原许可证保留在该目录，具体本地改动见
`NootedRed/LOCAL-CHANGES.txt`；两边没有被合并授权。

```sh
nix run .#joint-deps -- --out ./out/joint-deps
nix run .#verify-nootedred
nix run .#build-joint -- --ogkm /path/to/ogkm-620.70.06 \
  --deps ./out/joint-deps --firmware-source ./out/joint-deps/NootedRedUpstream \
  --out ./out/joint-build
```

联合入口运行 AMD 主机回归、构建 NootedRed，再运行 native 回归并构建 NVIDIA 两份扩展。
NootedRed 使用本机 CLT 的 kernel 编译/链接参数与 Research Release 宏，不需要完整 Xcode；
不宣称产物与 Xcode 逐字节一致。Lilu、MacKernelSDK 和 AMD 固件固定版本后只放入
被忽略的依赖/构建目录；固件逐文件校验，不改或上传到源码仓库。
冻结快照只收录固定源码清单，排除上游测试产生的临时探针。`--reuse-native PATH` 仅在
当前源码、冻结副本、产物哈希和联合版本全部匹配时重用已验证的 native 构建，并记录来源。

`joint-build-state.json` 固定两边构建记录及产物哈希。构建不安装、不写 EFI、不加载驱动。
统一部署工具另行核对当前 NootedRed 加载 UUID 对应的 EFI 副本、原配置哈希、两组双备份、
AMD/Lilu 离线依赖与 native 缓存；只替换已有 NootedRed 文件，不改 OpenCore 配置或启动参数。
恢复脚本同时覆盖 EFI 中的 AMD 扩展和系统 native 基线，安装后仍由用户手动重启。

## 文件布局

- `native/`：输出控制器、桌面资源桥、真实 CE 上传、拓扑、缓冲生命周期及诊断。
- `NootedRed/`：固定上游提交的 AMD 源码及本地联合改动，保留其许可证。
- `include/`：日志环和诊断 ABI；`tests/`：主机、并发、身份及恢复负向测试。
- `tools/`：离线分析、打包、安装与恢复程序的源码，**不代表可直接部署**。
- `nix/`、`flake.nix`、`flake.lock`：固定工具环境和显式构建入口。
- `upstream/`：native 构建所需的固定基础源码、补丁与构建脚本，不包含旧 Git 历史。
- `kernel/`、`helper/`：较早的现有传输后端诊断过渡，不能冒称已删除 Metal/Vulkan。

较早的 `build-diagnostic.py` / `prepare-diagnostic.py` 仅作历史源码保留，仍需原完整上游工作区；
Nix apps 构建当前 native 输出路径，不提供该历史过渡的独立构建。

`baseline.json` 只保留模拟测试所需的标准目标路径，没有本机哈希或 UID。
它标记 `fixtureOnly=true`，打包/安装流程拒绝将其当真实安装基线。
内核扩展部署必须重新完成可审核构建、root 离线缓存核对、双备份和恢复方案；不要从源码仓库
直接安装未知产物。0.1.12 联合更新已按用户授权本机安装，用户手动重启后的采集已核对联合加载身份；
源码提交不包含或分发部署副本与备份。

## 安全约束和许可证

源身份检查、平衡 pin、只读源快照、真实 GPU 完成、front/previous 排除、真实退役和
不确定 DMA 隔离必须保留。不能为了点亮或减少告警伪造资源、像素有效标记或完成事件。

保留上游 [LICENSE](LICENSE)、[NOTICE](NOTICE) 和第三方 `licenses/` 文本。
这是上游衍生的实验快照，不声称重新授权上游代码或 NVIDIA/Apple 依赖。
本地公开内容审核范围见 [PUBLIC-AUDIT.md](PUBLIC-AUDIT.md)。
