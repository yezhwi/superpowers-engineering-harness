# 终态证明维护：owned 目录发布协议补充设计 v3（待批准）

## 0. 状态、来源与不扩大的边界

用户仅选定“私有区预建目录，再原子发布”的路线，允许编写本补充设计；**尚未批准本补充文本，P-001 仍为 STOP_DESIGN_REVIEW，P-002 及以后仍停止。** 不实施、不运行测试/发布操作、不创建规范目录、不推进真实任务。

关联计划：`docs/superpowers/plans/2026-11-02-terminal-proof-maintenance.md`，获批原始 SHA256 `e02fa72891f75b1a647286d1b343e90bf5b9c7c3693ca212d1c706f37e6b3604`。本设计补充其 P-001/P-004 停点，不改写该计划或 v5 冻结原文。

只支持固定规范目录 `.harness/proof-maintenance`，与一份选中 Finding 和一份新事件同一 publication。不是任意目录发布 API、存储布局激活、目录迁移、GC、Plan 修订或 DONE 任务重认证设计。

## 1. 经 P-001 校正的现行事实

`publication_journal.prepare()` 用 `create=True` 自动创建规范父目录；恢复用默认 `create=False`。旧的“仅 stage 创建目录，规范父目录绝不创建”概括不正确。

但现行 v2：
- Member 只有 path/expected/payload，摘要及对象检查限定 regular file。
- 规范父目录创建早于初始 active journal，没有独立 mkdir 成员/归属；abort 不逆向撤销它。
- parents 都被当作已经存在且始终可打开的固定身份。

因此缺的是**同事务的目录所有权和可恢复生命周期**，不是能否调用 mkdir。本补充不把 create=True 当作满足停点，也不改掉旧普通文件行为来掩盖缺口。

## 2. 路线选择与必要语义细化

备选 A：直接在规范路径 mkdir，先写 INTENT，随后采集 inode/ACK。mkdir 后、身份确认前中断时不能仅凭同名空目录认领，只能保留不确定恢复状态。

选定 B：在该次 publication 的私有 retained slots 内创建空候选目录，先把候选 inode 和发布计划持久化，再以 no-replace rename 将**同一个目录对象**挂到规范路径。崩溃后可以用预先登记的身份区分“未移动/已移动/未知对象”。

这是对 v5 §8.2 的显式细化：规范路径的逻辑 owned mkdir 由“同事务私有 mkdir + 持久登记 + 原子发布”实现，而不是直接 `os.mkdir(canonical_path)`。私有预备不是独立的规范目录初始化事务；没有提前公开或单独提交规范目录。此细化须随本补充审查批准，不能从原计划自动推导实施许可。

回滚从规范位置**移回同事务私有 slot 并保留对象**，不物理删除目录。该动作撤销规范目录创建，不构成 GC；已提交目录绝不因后来事务失败而移除。

## 3. 最小协议边界与版本

提议新增一个严格的 ordinary publication journal 变体：
- `version: 4`，`kind: publication_owned_directory`，`purpose: finding_proof_maintenance`。
- v4 数字在所检查的普通 publication/recovery 代码中未被使用；不得复用已属于 storage 的 v3。实施前若发现版本冲突，停止再审，不临时换编号。
- 新 parser/replay 与 v1/v2 分开，旧文件事务继续原 v2；不把新字段塞入宽松的 v2。
- 维护用途第一次和后续已有目录时都使用该变体。前者包含一个 create-directory 成员，后者目录仅为固定身份依赖，没有目录创建/撤销动作。
- 限定一层固定目录、两个文件：选中 `findings/<原规范文件名>.yaml` 与 `proof-maintenance/<maintenance_operation_id>.json`。禁止其他 canonical 路径、任意目录、嵌套新目录或目录删除成员。

文件夹具的实际 Finding 文件名可与 id 大小写不同；必须由既有唯一 Finding 查找结果得到，不由本协议猜测或重命名。

### 3.1 不可变 manifest 的必要信息

规范编码与状态 frame 仍用现有原始摘要链原则；新增字段完整白名单须在实现前与本设计一一对应：
- publication_id（内部随机标识）、maintenance_operation_id（用户 preview 的操作身份）、版本/kind/purpose、根目录设备号/inode/路径。
- 固定私有 active/retained/slot/capability 的身份；规范现有父目录身份。
- `directory` 为恰好一个固定对象声明：path、模式 create/existing、expected-before 为 absent 或已验证身份；create 时包含 candidate-private-slot 名称及已持久的候选设备号/inode。
- 文件成员仍含 before/after 字节摘要、原/候选 inode 与私有 slot。Finding 父目录是既有父；事件父目录引用固定 directory 对象，不能假定它初始已在 canonical 位置。
- 初始完整写集合、依赖关系、执行顺序、不变字段、state；后续只有受限 progress/intent 改变。
- intent 明确成员、forward/abort、前后位置与预期身份；不能把 directory 当 regular file 做内容哈希。

`directory=create` 的不变事实是原规范名 absent、候选身份已知；`existing` 的不变事实是原规范目录同一真实 inode。不能在 apply 时把这两者互换。

### 3.2 preview、事件与重试的目录绑定

首次 preview 额外明确目录前提：固定规范路径预期 absent，或 existing 的设备号/inode；该前提进入 preview hash，Decision 反向绑定 preview。目录前提变化需重新预览/授权。**不改变 v5 §8.1 的固定 retry_key 字段集合**，通过其 preview hash 间接绑定。

create 情况的候选 inode 是授权后、规范公开前分配的物理身份，不在预览中伪造。新维护事件在完整 initial journal 之前固定其实际 `publication_id` 与 `directory_identity`；它们与候选/既存身份一致并纳入事件原始摘要，Finding 再引用事件摘要，避免循环。

成功重试按已提交最新事件与当前目录 identity 核对，不要求成功后目录仍 absent，也不把 old preview 的 before-directory 状态当作已提交重试前提。这与“发布后 Finding 不再等于 before-SHA”的分支规则相同。

本节是新协议所需的绑定细化，不授权来源登记修改 critical 审批、测试路径或其他既定字段。

## 4. 顺序与持久化

**dry-run 是严格只读路径**：不写任何文件，不创建私有/规范候选目录、不建立 staging/retained/journal，不运行会写入的 capability 探针。只能使用只读事实生成预览；实际能力探测留到明确授权的 apply 私有准备阶段，不能为让预览成功提前执行它。

### 4.1 读取/预备阶段：仅 apply，规范位置不变

1. 持有原 publication owner 的连续锁；拒绝已有未知 pending，固定根/现有父 fd，逐分量 no-follow。
2. 重查 preview/Decision、Finding、impact、所有证明、required 集、工作区与目录前提。规范目录为软链接、文件、其他类型或身份漂移直接拒绝。
3. 仅 apply 在该 publication 私有 slots 中预备文件候选。若目录 absent，在其中用独占 `mkdir(mode=0o700)` 创建空候选目录，受进程 umask 约束且不得放宽权限；固定其 fd/device/inode，确认空目录并同步目录与私有父。发布保留同一目录对象及其权限，不靠发布后 chmod 补救。预先存在的规范目录不擅自 chmod。
4. capability 检查仅在该私有 capability 空间，验证同设备的目录 no-replace move、返回与身份保持。不能直接在真实规范目录探测，不能改变全局 `publication_fs` 规则或宣称任意文件系统都支持；无能力或跨设备拒绝，无 copy/delete fallback。
5. 所有候选与身份完整后，持久发布初始 v4 journal，记录固定写集合与 directory-before/candidate。只有 journal durable 后才允许碰规范目录/Finding/事件。

在私有 mkdir 到 initial journal 之间中断：规范位置没有变化，残留私有对象不被后续操作自动认领、清扫或删除。它是保留的准备残留，不是已经发布的 canonical 目录；没有 initial journal 时不推导可回放的目录所有权。

v4 路径对 canonical 父目录只能按声明读取；禁止沿用旧 `prepare(...create=True)` 自动补 canonical 父目录。既有内部事务基础设施的管理保持原 owner，不把它们与本次目标目录混为一谈。

### 4.2 前向阶段：仅持锁原过程在同一事务内发布

**前向发布只发生在持锁的原 apply 过程中，恢复入口不得继续前向发布。** 所有动作的 intent 都必须先持久化，动作后同步源/目标父，再确认实际位置与身份并记录 progress：
1. create-directory 成员：`private_slot/candidate-dir -> .harness/proof-maintenance`，用 native no-replace move。目标已出现则拒绝，不交换、不覆盖、不改用“既有目录”模式。
2. 将该目录作为事件文件的当前真实父对象重新固定，确认仍是已登记 candidate identity（existing 模式则原有 identity）。
3. 发布该 operation 的新事件文件，目标必须 absent。
4. 用现有保留旧 inode 的文件发布语义更新选中 Finding。
5. callback 重查全部源、输出、目录身份与成员关系；现有严格工作区/审批/current-proof 检查不弱化。
6. 同步文件、目标目录及私有位置，再持久记 COMMITTED，随后按 owner 的 terminal retirement 规则完成。

顺序禁止按文件名字母排序覆盖依赖关系：先目录、再事件、再引用它的 Finding。对守约 Harness reader，中间态由 pending admission 阻止读取，不能把 namespace 多步操作宣称为对任意外部进程一次可见的原子改名。

### 4.3 目录 namespace 检查

- 本次 create 的目录初始必须为空；执行中只允许本事务声明的事件名，按成员 progress 判断当前应有/应无，目录本体身份始终相同。
- commit 时该新目录只应含本次声明的已发布事件。出现未登记成员要拒绝，不能将它当成事务拥有对象。
- existing 目录中的既有事件不属于本事务；不遍历其内容来授予额外读取权限，不清理或转移它们。这里只校验固定父身份、新事件目标 absent 以及本事务文件。
- 不宣称排除绕开锁的任意外部 writer。每次原子 move 前后必须复核；若检查后仍发生未知写入/替换，进入明确 partial/recovery-required，保留所有对象，不递归删除。不能为追求回滚干净而破坏未知对象。

## 5. 恢复与回滚

**恢复先按已登记身份结算已发生动作的位置；只要尚非 durable COMMITTED，就不再执行任何前向发布，而按前向顺序“目录 → 事件 → Finding”的逆序“Finding → 事件 → 目录”撤回。无法安全撤回时保持阻塞，不记录 ABORTED。** 已 durable ABORTED 的事务只校验撤回终态并完成退休，不重新 apply 或重复补偿；durable COMMITTED 仅按 §5.3 验证/退休。

VALIDATING、已执行 callback 或已完成所有文件移动，都不能代替 durable COMMITTED。恢复不得重新运行 callback 来补成提交，不得调用 apply 继续剩余前向成员。

### 5.1 已知目录 move 的中断判定：durable intent 与位置共同决定

初始 journal 已记录 create-directory 的候选 identity。恢复必须结合**已验证 frame 链中的 durable intent 方向、成员 progress、实际对象位置及 namespace**，不得仅凭位置推断动作阶段。`private=候选 / canonical=absent` 同时可能是 forward 尚未执行或 abort 已经完成：

| durable intent | 已登记候选的位置 | 结算与允许的恢复动作 |
|---|---|---|
| forward | 私有 slot 是候选，规范名 absent | 前向未执行；复核私有目录身份和预期空 namespace，仅结算为未应用，禁止补做 forward move，继续其余已应用成员的逆序撤回 |
| forward | 私有 slot absent，规范名是同一候选 | 前向已发生；按该 intent/progress 复核身份与应有 namespace，仅结算已应用事实，随后逆序撤回，不继续发布事件或 Finding |
| abort | 私有 slot absent，规范名是同一候选 | 逆向尚未执行；先确认该目录同一身份且为空（文件已按逆序撤回），才可执行规范位置到私有 slot 的逆向 no-replace move；不执行前向动作 |
| abort | 私有 slot 是候选，规范名 absent | 逆向已完成但持久结算可能未完成；**必须在私有 slot 复核身份及空 namespace**，再同步相关父目录并记录 RESTORED/清除该 intent；全部成员撤回终态复核通过后才可记录 ABORTED，不能归类为“前向未发生”而跳过复核 |

任何位置的候选出现未登记成员、两边同时有名、两边都无名、任一身份不符、规范位置为软链接/文件/未知目录，均保持阻塞/partial，不记录 ABORTED，不按同名空目录或相同内容猜测归属。

没有未结算 intent 时，按 durable progress 校验位置和 namespace：PREPARED 的候选应在私有 slot 且为空；APPLIED 应在规范位置并满足已登记文件成员进度；RESTORED 应在私有 slot 且为空。意图/进度/位置不一致不得通过重解释为另一方向修复。位置检查无论是否命中“动作已完成”分支，都不免除当前所在位置的 namespace 复核。

不需要在 canonical `os.mkdir` 后才第一次得知 inode，因此避免方案 A 的公开创建后无归属窗口。私有准备残留的不可自动认领规则仍成立，不能把这一点夸大成任何崩溃都可自动恢复。

事件/Finding 文件同样仅按各自 intent 和两位置身份/摘要结算发生事实，再进入逆序撤回；不能通过补做未发生的 forward move/exchange 达到意图终态。恢复中已处于 abort intent 的动作也先结算，然后只继续尚未完成的逆向动作。目录类型验证不适用 S_ISREG 或文件内容摘要。

### 5.2 未 durable COMMITTED 且未 durable ABORTED：按依赖逆序撤销

1. 如 Finding 已替换，按登记的原/候选身份恢复原 Finding；不覆盖外部新对象。
2. 如事件已发布，按登记身份将本事务事件移回其私有 slot 并保留；不能删除任何已提交历史事件。
3. create-directory 才可处理目录：确认同一候选身份且规范目录为空（本次事件已撤回），再 no-replace 移回本次私有候选 slot。
4. 移回后再确认身份/空 namespace；若是恢复时发现已经移回，也必须按 §5.1 的 abort 分支在私有位置执行同一复核，不能因位置相同或进度已是 RESTORED 跳过。同步父目录、记录该成员 RESTORED，并对全部撤回成员复核后才记录 ABORTED；私有目录含未登记成员时保持阻塞。目录和文件候选保留在私有区，不 unlink/rmdir，不需要 GC 权限。
5. existing 模式没有目录逆向动作；已有目录及其原有事件保持原位。

若任何步骤见到未知对象、未知成员、身份不足或名字冲突，保留已确认对象并明确阻塞恢复，不递归清空、不移除既有目录。并发不守锁 writer 可能导致补偿不能完成，此时不能承诺回滚成功或悄悄记 ABORTED。

create-directory 撤回后发生未知成员被检测时，也必须保持 pending/partial，不把未知成员随私有目录物理删除；是否能安全恢复其规范位置只能在同一已知身份/no-replace 条件下处理，不能覆盖后来对象。这是对象保全与明确失败边界，不是外部 writer 隔离承诺。

### 5.3 COMMITTED 与终态记录

- COMMITTED 后不得 abort 或撤回目录；显式恢复只验证并完成退休。
- 已提交目录成为后续操作的 existing 依赖；后续失败无权撤回首次目录或旧事件。
- retained 中允许的 slot/frame/manifest 集合须将该 directory slot 作为精确成员登记，并按终态判断它在私有还是规范位置；不进行递归未知对象清理。
- 原 BEGIN/Plan/task 状态不由 publication 协议修改；维护事件幂等不等于重放已不再最新的操作。

## 6. reader/version 与兼容规则

- `recover_pending_publications` 增加精确的 `(version=4, kind, purpose)` 分派；错误 kind/purpose、未知版本、畸形字段 fail closed。不碰 storage v3 的特殊路由。
- 旧程序面对 active v4 应因不支持而阻塞，不将它按 v2 恢复；这不是对任意旧脚本的隔离保证。
- v1/v2 常规文件发布与恢复保持原实现/测试；不能默认让所有 v2 文件写入使用新的目录协议。
- v4 的现存 parent/目录候选约束均写进 immutable manifest；reader 不从当前路径的形状补造缺失来源。
- 新协议能力只授权固定 proof-maintenance 用途。若需要另一个目录或额外成员，停止重新设计，不扩通用路径参数。

## 7. 审查/测试矩阵（只列计划，本轮未执行）

| 场景/边界 | 必须断言 |
|---|---|
| dry-run、规范目录缺失或存在 | 零文件写入；无私有/规范候选、staging/retained/journal 创建，无写入式 capability 探测 |
| 私有 mkdir 前后、initial journal 发布前 | 仅 apply 可到达；mkdir 传入 0o700 且权限不被放宽；canonical 不变，私有残留不被另一次操作认领/清扫 |
| initial journal 已持久、目录 intent 前后 | 无规范 mkdir 先于 durable authority；写集合固定 |
| 目录 move 前后及 progress 前后 | 联合 durable intent/progress 与位置判定；同 inode 在且仅在预期位置；恢复仅结算身份并逆向撤回，forward move/exchange 调用次数为 0，或安全拒绝 |
| 同一 private=候选 / canonical=absent，分别配 forward 和 abort intent | 前者为前向未发生、禁止补 move；后者为逆向已完成、必须复核私有空 namespace，不能靠位置复用前者分支 |
| abort 移回成功后、RESTORED/ABORTED 持久化前 kill，再向私有候选插入未登记成员 | 恢复在私有位置检测并阻塞，不跳过复核、不记录 ABORTED、不删除未知对象 |
| 无 intent、durable RESTORED 再恢复且私有候选含未知成员 | 仍复核当前位置与空 namespace，保持阻塞，不把历史进度当作当前完整性保证 |
| 目标竞争出现/软链接/文件替代 | no-replace 拒绝；未知对象原样保留 |
| 事件 move、Finding exchange、callback、commit 各前后 | 未 durable COMMITTED 时 Finding→事件→目录撤回，不再发布后续成员、不重跑 callback；仅 durable COMMITTED 可只退休，不混写另一套声明 |
| 所有文件已发布或 callback 已完成但 COMMITTED 未 durable | 仍只逆序撤回，不能恢复补提交 |
| durable ABORTED 再次恢复 | 仅校验恢复后的终态并退休，不重新 apply 或重复逆向移动 |
| 新建目录 abort | 先撤事件再移回已确认空目录；保留原 inode；无物理删除 |
| 预存目录 abort | 目录及既有事件完全不动，仅撤本次文件 |
| 未登记成员或身份替换、两边同存/同失 | 明确 partial/recovery required，不通过“同名空目录”猜归属 |
| 目录检查与 move 之间外部写入 | 检查后发现仍阻塞，不清空；不得伪报 ABORTED/完整回滚 |
| fsync/close/回调/退休失败 | 保留主错误与准确 committed/partial 结果，不因输出失败再重复 apply |
| v1/v2/v3/v4 与未知 reader | 旧文件协议不变；v4 只由新 reader 精确恢复；未知分派拒绝 |
| 成功维护重试且目录原先 absent | 以已提交目录 identity 判断，不重跑 before-directory 缺失检查、不新增目录/事件 |
| Context/真实维护隔离 | 全部在临时仓库；事件不进 evidence 扫描；不运行真实 Finding 维护 |

测试应含真正子进程 kill，而不是用异常模拟所有中断；用现有 macOS 同设备 no-replace 能力，未知耗时先小范围实测。未批准及进入实施前，本轮不运行这些测试或 capability 探针。

## 8. 对既有设计/计划的影响和下一停点

需要在本补充审查时显式接受的细化：
1. canonical owned mkdir 的执行方式为同事务私有候选目录原子发布；回滚移回私有并保留，不直接删除。
2. 为该固定用途新增严格 v4 journal/recovery 变体，类型化目录成员与依赖顺序；不冒充现有 v2 能表达。
3. 首次 preview 绑定目录 absent/existing 前提；事件追加实际 publication/目录 identity，成功重试使用发布后身份而非原 absent 前提。
4. 不守锁外部写入只保证尽力检测、对象保全与明确 partial；不保证任意进程隔离或所有故障自动恢复。
5. v2 补明恢复只结算已发生事实，未 durable COMMITTED 不继续前向发布，按 Finding→事件→目录撤回；无法安全撤回保持阻塞，不记 ABORTED。durable ABORTED 只校验退休。
6. dry-run 严格零写入，包括私有候选与写入式 capability 探测；apply 新建候选目录使用 0o700（不放宽 umask 后权限），预存目录不擅自 chmod。
7. v3 补明恢复结合 durable intent/progress、位置和 namespace；相同私有候选位置不等于相同执行阶段。abort 已移回但尚未 durable ABORTED 时仍须复核私有空 namespace；未知成员阻塞，不能跳过或伪报终态。

本补充尚未批准。原获批计划与 v5 副本字节保持不变，P-001 的输出仍是 STOP_DESIGN_REVIEW。只有本补充通过独立设计审查、用户明确批准，且将条件性 P-004 接口/恢复约定精确更新到另经审阅的计划后，才能重新评估 P-001；不能由作者自行改成 CONTINUE。

P-002 及以后仍不执行。本轮仅新增设计文档；不改产品、真实任务状态或 Decision，不执行维护/恢复/测试，不创建 canonical 目录，不写 Gate/DONE、不激活存储、不提交/推送/发布。
