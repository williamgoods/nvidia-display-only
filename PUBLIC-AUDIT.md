# 公开源码保存审核

本次上传是新仓库的单个源码快照，不导入原工作仓库的 Git 历史。

## 范围与排除

保留 native 源码、测试、Nix 构建入口和锁文件、构建所需的固定基础源码及许可证文本。
基础源码从固定本地提交提取；其 122 个输入文件逐项固定 SHA-256，编译前核对完整集合。

没有包含原工作区的 `out/`、日志、事件记录、安装回执、检查点、恢复备份、打包文件、
编译二进制、固件或 Apple SDK。真实安装基线未上传，`baseline.json` 是明确标记且不能
用于部署的模拟测试数据。原始本地材料和已安装驱动未被改动或删除。

新提交使用仓库所有者的 GitHub noreply 邮箱，不使用本机账号、主机名或默认本机邮箱。
没有创建 Pull Request、issue 或上游 review 评论。

## 内容检查

`tools/audit-public-source.py` 检查暂存区实际 blob，而不只检查工作树：

- 私钥、常见 GitHub/cloud/API token、密码赋值和带凭据的 URL 模式。
- 用户家目录、显式机器 UUID/序列号及本地额外敏感词。
- 二进制内容、符号链接、非源码产物及 GitHub 大文件限制。
- 模拟 baseline 的 fixture 标记，避免发布本机真实安装哈希和 UID。

完成前的扫描没有未处理的命中项。人工复核确认 `/Users/Shared` 是公共系统路径的安全
说明，不是个人家目录；保留第三方许可证中已公开的作者姓名/邮箱和 Required Notice，
没有将其误删成“个人信息”。Nix 锁文件只含公开依赖 URL、版本和哈希。

这是模式检查与人工审核，不是“绝对不存在任何敏感信息”的保证，也不是重新授权声明。
新增日志、报告或依赖时必须重新审核，不能只依赖 `.gitignore`。

## 构建验证

- Nix `doctor` 已运行：Intel macOS、Apple CLT/Kernel.framework 头文件和 122 个基础输入通过。
- Nix `flake check` 已通过，Python/入口脚本语法及 Nix 输出可求值。
- Nix native 构建已实际完成：NVDCore、NVDisplayOnly 和日志采集器编译通过。
- 两个 kext 二进制与此前冻结的 0.1.5 构建逐字节一致。
- 原 26 个 native C/C++ 实现/头文件保持逐字节一致；没有改变运行时显示和内存保护约束。
- 完整主机测试以及基础源码内容、文件集合、符号链接和版本变更的负向测试通过。

实际内核编译仍使用本机 Apple CLT/SDK；Nix 固定的是工具环境和构建入口，不冒称无宿主
依赖的纯 Nix kext derivation。验证复用了匹配的 NVIDIA Darwin RM/NVKMS 基础静态库；
未在这次发布中重新执行从全新 NVIDIA 源码开始的整个基础构建，也未重新安装或重启。
