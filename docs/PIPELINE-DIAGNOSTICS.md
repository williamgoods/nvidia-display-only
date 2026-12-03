# 0.1.12：事务、排队、合并与慢 CE 关联诊断

本轮只增加主机观测，保留实际源身份、平衡 pin、只读快照、真实 CE 完成、front/previous 排除、
真实 scanout 退役及不确定 DMA 隔离。没有启用性能请求、修改频率、链路控制或取消同步。
构建与主机测试不代表已安装、硬件验收或性能改善；同负载实机开销和卡顿关联仍待验证。

## 新事件及身份

旧编号、版本 1 日志格式、64 字节记录和日志环容量不变。新增事件为 54–62。
日志仍非阻塞、可能丢失；不完整关联必须保持未知，不能把缺失记录解释成零耗时或零合并。

| 编号／事件 | session / frame | value0 | value1 |
|---|---|---|---|
| 54 `transaction_begin` | framebuffer boundary epoch／实际 perform 操作 ID | 原始事务 ID（available 才有效，0 可为合法 ID） | 保留 |
| 55 `transaction_end` | 同上 | 主机 wall ns | 原始 `NvdBootReason` |
| 56 `transaction_source` | 同上 | 实际 capture 源操作 ID | 保留 |
| 57 `queue_publish` | engine epoch／真实快照序号 | 发布时观察到的 SNAP_READING 序号；没有读者时为 0 | 保留 |
| 58 `queue_coalesced` | engine epoch／取代它的新快照序号 | 实际被淘汰的 READY 序号；unavailable 时不得使用 | 当时观察到的读者序号 |
| 59 `prior_flip_pending` | engine epoch／当前输出快照序号 | 先前 accepted frame（prior_known 才有效） | 保留 |
| 60 `prior_flip_wait` | 同上 | 首次 pending 查询返回到首次非 pending 查询返回的 wall ns | 先前 accepted frame |
| 61 `capture_gate_busy` | framebuffer boundary epoch／源操作 ID | 失败 try-lock 后读取的诊断路径标签 | 保留 |
| 62 `link_sample_context` | **请求采样的 engine epoch／慢帧序号** | 对应 device_link 的 **framebuffer boundary epoch** | 真实请求观测到采样返回的 wall ns |

`transaction_end.result` 是原始 IOReturn；`capture_gate_busy.result` 是原始 NvdBootReason，
不能把二者混为 GPU 失败。诊断采样结果仍是 NvdLinkResult，失败不改变输出状态。

available=1、clock_invalid=2。`queue_coalesced` 的 begin_drop=4、publish_drop=8 标明原 ring 操作；
prior_known=16、waited=32 用于先前翻转观测。标记只在对应事件内解释。

### 事务／源关联

`performTransaction` 第一条本地观测开始计时，返回路径记录实际 IOReturn 和原因，包括空事务、
busy、源拒绝及 Gamma 失败。它**不包括此前浏览器产帧、系统合成或 producer barrier**。
这些前置阶段仍是盲区，不能把事务入口间隔直接当作 AMD GPU 执行时间。

关联链必须逐段使用实际身份：

```text
boundary epoch / perform operation
    → transaction_source 的 capture operation
    → 原 source_link 的 engine epoch / snapshot frame
    → 原 worker / CE / flip 事件
```

不能因两个 ID 数值相同而跨 epoch 直接连接。源消费结束不等于 GPU 或物理 scanout 完成。
本轮没有改变 `isTransactionComplete` 的返回语义，也没有添加私有 GPU 完成查询。

### 快照排队与合并

在原 snapshot lock 内读取固定三个槽的状态，在原 `snapshot_begin/publish` 后比对真正移除的 READY
身份和原 dropped 计数。只记录一致的实际序号；不一致时明确 unavailable，不推测旧帧 ID。
没有修改固定上游 snapshot ring 或它的行为：仅淘汰待处理 READY，不改写活跃 READING 的像素。
原 `coalesced` 总量记录保留，新的细节记录只作身份关联，不能相加成双倍的合并数。

`queue_publish` 到 `worker_wake` 是快照驻留主机时间，包含队列和调度，不是隔离的线程唤醒延迟。
发布时的读者标签是一个状态观察，不能据此保证整个驻留期间都是同一个阻塞者。

### 先前 flip 完成等待

复用原 `getFlipPendingStatus` 返回，不增加调用或修改 250 us 轮询间隔。
首次 pending 时记录 begin；首次非 pending 时记录终止时长。
没有 pending 的实际终止查询明确记录有效零，丢失记录或没有终止查询仍为未知。
boot/control handoff 没有可用桌面帧 ID 时，prior_known 不置位。
故障／drain 中无终止记录的区间不被伪造成成功完成。
这不是物理 VBL 时间或 monitor scanout timestamp。

### capture 门锁路径

所有本地 framebuffer gate 获取／释放保留原 blocking／try-lock 方式、原范围和顺序。
只有成功取得真实递归锁后才设置诊断标签，释放前恢复外层标签。
路径为 mode、timing、backing acquire/valid/release、gamma get/set/transaction、WSAA、service、capture、power、stop。
失败 try-lock 后做一次原子标签读取，不等待、不打印内核地址／线程 ID，不改变源解锁／pin 清理。

**标签可能在失败 try-lock 与读取之间改变**；已知路径是采样观察，不是证明当时持锁者的精确身份。
标签为 unknown 时输出 null，不能填成 service 或 capture，也不提供隔离的锁等待耗时。

## 慢 CE 触发的只读链路采样

普通采样仍最多每秒一次。仅日志开启且本帧从 worker 开始到实际 CE 完成观测至少 7 ms 时，
输出工作线程把真实 tick、frame、engine epoch 写入有界最新值 mailbox；不在该线程读 PCI 配置。
这个阈值是诊断触发阈值，不是所有显示模式的帧时限，更不是纯 GPU 执行时间。

framebuffer 服务线程在原 gate 内有界读取 mailbox（最多两次快照尝试），不跨 gate 留存 engine 指针。
实际 PCIe Link Status 读取仍在 capture gate 外，由服务线程执行：

- 普通读取至少相隔 1 秒。
- 有有效慢帧请求时允许额外读取，但**任意两次实际读取至少相隔 500 ms**，即任意半开 1 秒窗口最多两次。
- 日志关闭、请求倒退或请求已超过 1 秒则不再触发额外读取；时钟倒退不绕过频率上限。
- mailbox 只保留最新诊断请求，服务线程每 100 ms 运行；短片段可能被错过，不能保证每个慢帧都有新采样。
- `link_sample_context` 必须按实际 tick/head/boundary epoch 匹配 `device_link`；独立记录请求年龄、
  可用性、原始结果及读耗时。滞后数百毫秒的状态不能被称为该帧真实状态。
- 不写 PCI 配置，不改链路、GPU 频率、功耗策略或现有完成检查。

额外读取和逐帧日志都增加开销，最多两次／秒的预算不是零开销或实机验收结果。
采集 metadata 的 `pipelineDiagnostics` 记录版本及阈值，但加载新版本仍需独立身份核验。

## 离线输出及回归

新版 decoder 支持追加事件，保留旧事件字段。analyzer 仅在实际存在新事件时输出
`pipeline_diagnostics`：事务／capture 耗时、真实源关联、队列驻留、具体替代关系、先前 flip 等待、
门锁观察和链路请求年龄。旧日志没有这部分，不是“测得零”。原旧格式分析结果必须保持一致。

主机测试覆盖实际事务返回路径、源访问清理、递归路径标签、真实 READY 替代且不改读者、
有界一致 mailbox、正常／请求限频、无效时钟、失败／缺失记录和旧日志兼容。
实机上需继续用相同分辨率／刷新率、同一网页及同一滚动动作做对照；不能从不同负载宣布性能改善。

## 当前验证状态

联合 Nix 构建中的 AMD／native 主机回归、两边扩展编译链接及采集器编译已通过。
当前源码、冻结构建副本、联合清单和扩展产物哈希已核对；固定上游输入与依赖未修改。
两份既存 0.1.11 采集使用新版分析器复算，完整分析结果与旧结果一致。
这些验证不包含真实硬件完成、额外诊断开销、浏览器产帧或卡顿改善验收。

经用户明确授权，已从 0.1.11 完成 0.1.12 联合磁盘安装：native 文件、正式 AuxKC 的版本／路径／UUID
与候选构建匹配，EFI NootedRed 文件与对应联合构建匹配，OpenCore 配置哈希未改变。
用户手动重启后，2026-12-03 的采集已核对 native 0.1.12、NootedRed 1.0.1 和 `joint-0.1.12-nr1.0.1` 加载身份。
这是加载核验，不等于诊断开销、性能改善或长期稳定性验收；原安装回执的硬件未验证边界不改写。

0.1.12 是新的诊断候选身份，NootedRed 仍为 1.0.1，配对身份变为 `joint-0.1.12-nr1.0.1`。
AMD 的渲染和同步行为没有改变。联合部署入口只新增
`0.1.11 → 0.1.12` 路径：核对上一联合基线的实际 EFI 副本、加载 UUID、配置哈希及双备份，
再建立本轮 native／EFI 双域各两份备份、校验恢复脚本并执行 root 离线依赖／缓存检查。
不修改 OpenCore 配置，不热加载或卸载驱动，不自动重启；磁盘安装状态与重启后的加载核验分开记录。
