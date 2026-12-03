# 0.1.9 源同步、yield 和 VBL 边界诊断

本版用于验证间歇卡顿的候选原因，没有改变 `IOSleep(1)`、轮询间隔、线程策略、
Gamma、真实 CE 完成、上一翻转核验或缓冲生命周期。主机测试和构建不能证明实机性能改善。

## NVKMS yield

固定上游 `os-nvkms-xnu.cpp` 及 `upstream/inputs.json` 不变。提取器仅在生成的构建副本中，
将唯一的 `nvkms_yield()` 函数体转接到 `native/kms-yield.cpp`；它仍然执行一次 `IOSleep(1)`。
锚点不匹配会拒绝提取。新增独立的内核私有诊断接口，不修改 RM/KMS 接口 ABI。

引擎在同步 `applyModeSetConfig` 前注册当前线程的栈上 probe，返回后由同一线程注销。
16 个固定槽位不分配内存、不等待锁；嵌套或槽位满时拒绝诊断注册，翻转仍照常执行。
其他线程不读取或写入该 probe。没有全局“最近一帧”归因，也没有异步回调持有栈对象。

`flip_yield`（43）与 `output_call/flip_apply` 共享调用返回 tick、session/head/frame：
value0 为 scope 内 yield 的累计 wall ns，value1 为实际次数。available 标记成立且时钟有效，
才将零解释为测得没有 yield；缺失、注册失败或接口不可用均不能填零。
control 标记的 frame 为 0。范围仅覆盖引擎的同步 surface 提交，不覆盖独立 Gamma 提交、
启动 modeset 或其他线程工作。时钟倒退只影响诊断有效性，不制造 GPU 故障。

`NVDKmsYieldCalls/TotalNs/MaxNs/SlowCalls/InvalidClocks/ScopeRefusals` 是 **core 生命周期**
全量计数，包含 scope 之外的 yield。耗时包含调度，不能当成线程 CPU 时间或纯锁等待。
某次慢 flip 中确实发生 yield，也不等于已证明它导致主观卡顿。

## 源表面同步

`source_lock_call`（44）记录 `IOSurface::lockSurface(1)` 的真实调用边界和原始 IOReturn。
`source_capture`（45）记录整个 framebuffer capture 的 wall ns 和原始 `NvdBootReason`；
成功为 0，包含源锁、身份检查、映射、CPU 快照、解锁和其中的诊断开销。
早期拒绝仍记录 capture，没有 lock 事件不等于 lock 耗时为零。

这两个事件的 frame 是源操作 ID，session 使用 framebuffer 独立的 `NVDBoundaryEpoch`，
不是引擎快照序号。`source_link`（46）才提供真实快照关联：session/head/frame 属于引擎，
value0/value1 是源操作 ID/源 boundary epoch。即使数值偶然相同，也不能省略此显式关联。
快照被拒绝或日志丢失时可能没有 link；已发布但随后合并的快照仍可保留 link。

`NVDSourceLock` 和 `NVDSourceCapture` 各有 Calls、TotalNs、MaxNs、SlowCalls、Failures、
InvalidClocks 六个属性，属于 **framebuffer 生命周期**。锁耗时是 CPU 访问同步时间，
不能单独推出 AMD GPU 执行耗时、频率或功耗。生产者 barrier 和此前 WindowServer 产帧仍未计时。
源身份、平衡 pin、只读映射和锁定方式保持不变。

## VBL 交付

NVKMS 硬件回调仅在原 callback lock 内累积真实观测的首个/最后一个 tick 和回调数，
随后仍通过原事件源交付。family 回调入口立即捕获实际 tick；没有启用的回调时没有交付时间。
每次事件源 action 仍只调用一次原 family 回调，不重放合并事件。

`vbl_delivery`（47）和 `vbl_signals`（48）共享 boundary epoch、head、action 序号及入口 tick。
前者 value0/value1 是首个回调到 family 入口的 wall ns/累计硬件回调数；
后者是实际事件源 count/最后一个回调到 family 入口的 wall ns。available 及有效时钟缺一不可。
没有可用锚点时，解析器输出 null，不以零冒充无延迟。

硬件回调累积与事件源 signal 之间存在真实竞态：action 可能先取走累积锚点，后收到残留 signal。
`count_skew` 明确标记两种计数不相等，`batched` 表示任一种计数超过 1。
两者均不代表物理丢 VBL 或显示器掉帧。该时间是主机回调观测到 family 入口的延迟，
不等于硬件 VBL 精确发生时间、scanout 时间或输入到显示延迟。
非正事件源 count 保留原始有符号值并标记 skew，不计入累计正 signals；不钳制成零。
首/末回调观测之间发生的时钟倒退同样标记无效，不生成看似有效的延迟。

普通 action 每 32 次记录一对；延迟至少 250 us、batched、count skew、无锚点或无效时钟均尝试记录。
因此日志百分位有选择偏差；丢失一半记录的 pair 不参与汇总。
`NVDVblObserved/Actions/Signals/BatchedActions/CountSkew/Undelivered/TimedDeliveries/TotalDelayNs/`
`MaxDelayNs/LateDeliveries/InvalidClocks` 是 framebuffer 生命周期全量属性。
TimedDeliveries 包含有锚点但时钟无效的尝试，TotalDelayNs 只累加有效时钟。

## 格式、采集与验收

旧事件编号、日志版本和 64 字节记录不变。边界标记位为 available=1、clock_invalid=2、
control=4、batched=8、count_skew=16、sampled=32、late=64。
源锁和 capture 每次尝试记录；yield 每次引擎 flip 尝试记录。所有计时均增加开销。
日志环仍为非阻塞写入，需检查 lost、覆盖和不完整记录；没有日志不证明没有执行。

采集器保留新属性的开始/结束快照。属性约每秒发布且独立读取，平均值和计数频率只能近似解释。
源/VBL 差值要求同一 `NVDBoundaryEpoch`；引擎计数另要求同一 `NVDTiming.epoch`；
yield 总量还需确认 core 身份不变。生命周期最大值不能相减成区间最大值。

主机回归（含 59 项升级／恢复测试）、native 构建和 Nix flake check 已通过。
40 项构建源码哈希与当前源码及冻结副本匹配，两份内核扩展的 4 项产物哈希和 0.1.9 版本一致；
native 编译、链接及采集器编译没有诊断，新增 yield 符号已链接。旧 0.1.8 实机日志重新分析时，
原阶段、事件计数、故障、每帧及调度结果保持一致，缺少的新 probe 明确报告 missing。
上述为构建时检查，不代表实机性能验收，原构建记录继续保留 installable=false。

升级工具仅增加显式 0.1.8 → 0.1.9 契约，原严格版本、哈希、双备份和恢复条件保留。
后续经用户明确授权，已完成 root 离线缓存链接、两份 0.1.8 更新前备份和原已知可用恢复备份的核验，
并安装 0.1.9。独立读回确认磁盘文件与审核构建、正式缓存与下一次启动缓存匹配；安装时仍加载
0.1.8，没有热加载、卸载或自动重启，等待用户自行重启。构建记录没有被改写为硬件验证通过。
实机验证需在同一模式、动画及采集条件下复现，
并以回车标记主观卡顿，逐帧比较源锁、yield、工作线程和 VBL。不能根据不同负载的采样宣称改善。
