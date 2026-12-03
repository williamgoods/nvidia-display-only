# 0.1.6 Gamma／夜览支持

0.1.5 外屏已出图，但缺少 `setGammaTable`，系统颜色设置返回“不支持”。
0.1.6 新增真实 NVKMS 输出 LUT 更新；主机测试和 Nix 构建通过，已在同一台主机安装，
用户重启后确认可用。此单机反馈不替代颜色曲线测量或下面的完整实机验收。

## 接口与格式

- 两种 `IOFramebuffer::setGammaTable` 都支持：1／3 通道、每通道 2–4096 项、1–16 位。
  输入为 Apple 的 R/G/B planar 字节或字；未对齐的 16 位输入也逐字节读取。
- 转成 1024 项 UNORM16，保留精确端点，非 VSS OLUT 带 32 字节零头和复制末项，总共 1025 项。
  使用 pitch-linear R16G16B16A16 的真实 scanout allocation，优先 VRAM，再尝试系统内存。
- 只有硬件报告支持 UNORM16、1025 项 OLUT 才接受该接口。非法参数、分配失败和提交失败
  返回实际错误，不假装颜色已经生效；全黑表也不会被静默忽略。
- RGB Gamma scale 默认为 16.16 的 1.0，支持设置和读回。IOGraphics 在送表前已应用
  connection scale，因此不对传入 LUT 重复乘缩放。

桌面事务模式还可能携带 `IOAccelDisplayPipeGammaTable2`。新增 post-gamma 路径在复制
桌面图像之前处理颜色，也处理没有图像的颜色事务。显式移除表会恢复线性输出。
Gamma 数据在事务持有期间转换为驱动自有整数数据，不把框架对象交给异步复制工作线程。

事务适配限定 **Darwin 24 x86_64、SDR 的 [0,1] 范围**。已核对当前系统导出的
`getTransactionDirtyBits`、`getPipePostGammaTable`、`getTableCount`；只调用整数 getter。
Gamma 对象的 data/length 字段位于 `+0x10/+0x18`，数据头为 16 字节，后接每项 16 字节的
IEEE754 RGB 值。代码核对对象类型、getter 与头部 count 一致、完整分配长度、数值范围，
用整数解码，不调用使用 SSE 的浮点 getter，也不记录对象或内核地址。
这仍是版本特定的私有 ABI；系统更新后需重新核对，不支持未知范围、NaN、Infinity、
pregamma/HDR/post-CSC VID 事务，不对不支持的阶段返回“已应用”。

## 提交与资源安全

帧缓冲 gate 串行颜色请求、访问状态和模式操作。有 GPU 输出引擎时，颜色提交同步取得
引擎的工作循环 gate，与桌面 flip 串行；`runAction` 不表示切换到引擎线程。
CPU 输出路径直接使用仍被控制器持有的 boot surface。

颜色提交先等待前一笔 primary flip 完成，然后把新 OLUT 与**同一张当前画面**一起提交，
设置 primary `surfaceChanged` 以取得新的完成通知。单独改 OLUT 可能只读到旧通知，
因此不能把旧的“没有 pending”误当这次颜色提交已完成。颜色提交不改显示模式，不上传
像素、不计为新桌面帧、不放宽 CE 或 front/previous 的保护。即使请求不要求 VBL 同步，
本实现仍采用不撕裂的提交并等待通知，保证 LUT 退役的安全边界。

两张 LUT 的 front 和 pending 都不可写；只有接受提交且观察到新 primary 通知完成后，
旧 front 才可再用。提交失败不证明硬件没执行，超时也不证明资源不用了：此时停止输出引擎，
保留 LUT、像素目标和 KAPI device 直到重启。仍在使用的 LUT 不在 stop/free 时释放。
没有“成功返回但保留旧表”的伪成功路径。

休眠期间只保存最新请求，日志标记 deferred，不宣称已应用到关掉的显示引擎。
模式切换／恢复的 full modeset 带上已保存的 LUT，已应用且未改变的表只重提交、不重写。
CPU/GPU handoff 的普通 flip 不改变 OLUT。以上软件路径已测试，但真实系统睡眠仍待验收。

## 诊断与实机验收

颜色事件追加到既有日志 ABI，不改变旧事件编号：
`gamma_caps`、`gamma_request`、`gamma_saved`、`gamma_submit`、`gamma_latched`、
`gamma_failed`、`gamma_scale`、`gamma_transaction`、`gamma_result`。

请求记录通道数、项数、位宽和同步要求；保存记录 generation 和 deferred；
提交记录原始 KAPI bool、原始 flipResult、LUT slot 和 replay；完成记录实际观察到的 generation。
`gamma_result` 是整个设置调用最终的 IOReturn，和“已保存”或“KAPI bool=true”是不同含义。
颜色 generation 独立于桌面 frame/session，解析器提供独立 `gamma_generation`。
日志不包含像素、表的全部内容、物理地址或机器标识；字符串日志仅初次几笔和错误输出。

IORegistry 状态包括 `NVDGammaRequests`、`NVDGammaSavedGeneration`、
`NVDGammaAppliedGeneration`、`NVDGammaCommits`、`NVDGammaCompletions`、
`NVDGammaFailures`、`NVDGammaDeferred`、`NVDGammaUncertain`。
`tools/decode-log.py` 保留原始结果，`tools/analyze-log.py` 给出颜色摘要与
“提交到完成通知观察”的主机耗时；这不是色度测量或物理扫描时间戳。

通过 Nix 构建，并在另外明确授权的部署中完成备份、恢复入口、root 离线核对后，由用户冷启动。
随后验收：

1. 确认加载的是同一构建的 0.1.6，而非仍在运行的 0.1.5。
2. 静止桌面上开／关夜览并改变色温：检查屏幕实际变暖／恢复，而不只看 CoreGraphics 软件读回。
3. 对照请求、saved、submit、latched 和最终 IOReturn；无 deferred 时最新 generation 应有完成记录。
4. 在受控的模式／CPU-GPU 访问切换后检查颜色保持、持续出图及原 CE/退役计数；
   睡眠／唤醒单独测试，有恢复方案后再做。
5. 任何拒绝、超时或 `NVDGammaUncertain=1` 都不是验收成功；保留本地诊断，上传前重新脱敏。

主机测试覆盖整数与事务转换、边界、暖色／非单位通道值、immutable front/pending、
同 surface 的新通知、模式重提交／defer、CPU/GPU 路由、分配／map／surface 失败、
提交返回与执行不一致、前后通知查询失败、前后 timeout，以及日志原始结果与 ABI 兼容。
测试替身不能证明显示器真实改变色温，也不能证明所有 Darwin 24 更新的私有 ABI 一致。
