独立 HDMI/DP 输出驱动，源码快照版本 0.1.5。

AMD 负责应用和桌面渲染，NVIDIA Copy Engine 复制驱动自有快照到私有显存，
NVKMS 显示引擎负责外接显示器输出。RM/GSP、NVKMS 和固件仍是真实依赖。
不向应用提供 NVIDIA Metal/OpenGL/Vulkan 渲染设备，不声称重写了固件或未公开硬件协议。

0.1.5 已冷启动出图，但夜览尚缺真实 Gamma/输出 LUT 路径。残余 scanout 告警、
帧合并和调度长尾需继续分析；热插拔、DPMS 和系统睡眠唤醒未完整验证。

使用根目录 README.md 中的 Nix 入口构建。Nix 固定构建工具，实际编译使用
本机 Apple CLT/SDK；必须有固定版本的上游源码和 NVIDIA 620.70.06 Darwin 基础。
本源码仓库不包含可直接部署的安装包、原始日志、备份、SDK、固件或构建二进制。

不得弱化真实源身份、平衡 pin、只读快照、真实 GPU 完成、front/previous 退役、
不确定 DMA 隔离。提交接受不等于物理扫描完成，主机耗时不等于纯 GPU 时间。
