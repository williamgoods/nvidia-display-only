# nvidia-display-only

实验性的 macOS 输出驱动：AMD GPU 渲染应用和桌面，NVIDIA Copy Engine 将驱动自有快照
复制到私有显存，再由 NVIDIA 显示引擎从 HDMI/DisplayPort 扫描输出。

本仓库从 0.1.5 的出图源码快照继续开发，当前源码版本为 0.1.6；不是上游 Pull Request，也不是通用安装包。
源代码、测试和 Nix 构建入口保留；本机日志、恢复备份、安装回执、固件、SDK 和二进制未上传。

## 当前状态

0.1.5 已在一台 Intel 架构 macOS 15 主机上冷启动出图，外屏 2560×1440、约 144 Hz，
HiDPI 逻辑尺寸 1280×720。三个私有目标的整帧 GPU 上传/回读自检通过，桌面事务持续提交。

仍是实验版：

- 0.1.6 已补齐传统 Gamma 接口和 SDR 桌面 post-gamma 事务的真实输出 LUT 路径，
  主机测试和 Nix 构建通过；已在同一台主机安装，用户重启后确认可用。
  这是单机使用反馈，不替代颜色曲线测量、完整颜色功能或长期稳定性验收。
- 一分钟自然桌面采样没有驱动故障或日志丢失，但有待提交帧合并和完成观测长尾。
- 启动时仍有旧式 scanout 初始化告警；热插拔、DPMS、睡眠唤醒和长期稳定性未完整验证。
- 首版只面向一台外接显示器、BGRA8 SDR、macOS 15 / Darwin 24 x86_64；不提供 NVIDIA
  应用 Metal/OpenGL/Vulkan 渲染设备、HDR/VRR、音频、视频编解码或笔记本背光。

提交返回不代表物理扫描完成；主机观测 DMA 等待不代表纯 GPU 执行时间，也不是输入到显示延迟。
详细的非敏感进度说明见 [docs/STATUS.md](docs/STATUS.md)。
颜色实现、版本限制、诊断字段和实机验收要求见 [docs/GAMMA.md](docs/GAMMA.md)。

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
nix run .#build -- --ogkm /path/to/ogkm-620.70.06 --out ./out/native-0.1.6
```

从一份全新的、未经修改的 NVIDIA 620.70.06 源码准备基础：

```sh
nix run .#foundation -- --pristine /path/to/pristine-ogkm-620.70.06 --out ./out/foundation
nix run .#build -- --ogkm ./out/foundation/ogkm-620.70.06 --out ./out/native-0.1.6
```

基础构建应用上游补丁并重建 Darwin NVKMS，移除 Linux 专用的外部 return thunk ABI。
如果已有旧 Darwin 基础、但尚未生成 `NVDarwin_x86_64/libnvkms.a`：

```sh
nix run .#rebuild-kms -- --foundation /path/to/foundation
```

也可以 `nix develop`，使用 `nvd-doctor`、`nvd-verify`、`nvd-build`、`nvd-foundation`。
这些入口拒绝覆盖已有输出，检查固定基础输入，没有安装、驱动加载/卸载或重启操作。
完整的首次基础构建依赖 NVIDIA 源码及 Apple 工具；未随本源码快照分发固件或静态库。

## 文件布局

- `native/`：输出控制器、桌面资源桥、真实 CE 上传、拓扑、缓冲生命周期及诊断。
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
直接安装未知产物。当前已安装驱动和本地恢复材料没有被本次源码发布改变。

## 安全约束和许可证

源身份检查、平衡 pin、只读源快照、真实 GPU 完成、front/previous 排除、真实退役和
不确定 DMA 隔离必须保留。不能为了点亮或减少告警伪造资源、像素有效标记或完成事件。

保留上游 [LICENSE](LICENSE)、[NOTICE](NOTICE) 和第三方 `licenses/` 文本。
这是上游衍生的实验快照，不声称重新授权上游代码或 NVIDIA/Apple 依赖。
本地公开内容审核范围见 [PUBLIC-AUDIT.md](PUBLIC-AUDIT.md)。
