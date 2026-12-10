# 显式跨 HEAD 的终态 Finding 证明维护设计（待批准）

状态：设计草案 v5（仅记录状态白名单与预算两项决定）；方案 2 已由用户选定，§12 两项决定已确认，完整设计仍待另行一句话批准。没有实现授权、运行时维护授权或 Gate 豁免；全文批准前不得据此编写实现计划或建立实现任务。
代码基线：5c1f80f9a34c80c07a2dcd2763800c908c4fe69d。

## 1. 要解决的问题与已证实事实

只解决同一当前任务内，adversarial Finding 已 VERIFIED/CLOSED 后，因产品改动、暂存或提交而失效的证明如何合法更新。

临时仓库真实回执复现结果见 terminal-proof-diagnosis-result.json：
- 原 CLOSED 批量证明有效；同 HEAD 改产品后 GREEN 报 EVIDENCE_WORKSPACE_STALE。
- 已有新的真实 GREEN，原生 refresh-proof 仍拒绝 CLOSED；CLOSED -> FIXED 也被拒绝。
- 暂存本身可改变 workspace 指纹。
- 提交后，历史 RED 即使关闭当前 workspace 匹配，也仍报 EVIDENCE_HEAD_MISMATCH。

因此，不是单纯增加一个 CLOSED 判断；必须分离“历史缺陷复现事实”和“当前回归/覆盖事实”。Context 的证据收集会记录 STALE，但 INVALID/MISSING 会中断；其后 Gate 评估仍可能因旧 Finding 证明无效而失败。维护必须能在这种失败下执行，但不能跳过输入校验，更不能把独立 schema 的维护 JSON 混入通用证据扫描。

## 2. 备选方案与选择

A. 仅同 HEAD 刷新：最小，但不能解决提交后历史 RED 的 HEAD 不同。
B. 显式跨 HEAD 维护：历史 RED 绑定经审阅的原始来源，当前 GREEN/闭环证明绑定当前 HEAD/workspace。用户选择本方案。
C. 每个 HEAD 新建验证任务：现有可用兜底；不提供同一任务内的终态维护。

除 §12 明确记录的状态白名单与预算两项决定外，下文的接口名、迁移准入和结构等仍为作者提出的设计选择；两项决定与各轮评审不代替完整设计批准。

## 3. 范围与不做的事

第一版：
- category 仅 adversarial；status 仅 VERIFIED/CLOSED；Finding.task_id 必须等于当前任务。
- **已确认的状态白名单**：当前任务仅 IMPLEMENTING / VERIFYING / REVIEWING；这不是“所有非 DONE 状态”。维护不推进或回退任务/Finding 状态。
- 单回执与批次均支持，但保持原证明种类，不借维护做 single/batch 格式迁移。
- 同 HEAD 和跨 HEAD 使用同一准入流程；无自动刷新。

明确不支持：
- 已归档任务、跨任务搬入旧 Finding、REJECTED/FIXED 的新流程、诊断类或 Alignment Finding。
- 当前任务为 CREATED/CLASSIFIED/SPECIFYING/PLANNED/REPRODUCING/FIXING/BLOCKED/GATING/CONVERGED/DONE 或任何其他非白名单值时更新（不论该值是否属于现有任务枚举）。REPRODUCING、FIXING、BLOCKED 不因“未完成”而获准。原有 Gate/DONE 是原版本验收，不靠换引用维持“当前通过”。已完成任务的新版本验证仍新建验证任务；不新增状态机边，不修改历史已完成任务。
- Plan/REQ/INV 证明关联自动刷新、Plan 追加、GC、真实存储激活/迁移/删除、发布或提交。
- 放宽全局 validate_evidence 的 HEAD/新鲜度规则，或旧读路径的 no-follow/大小策略。

限制解释：如果期待直接维护 DONE 任务、同时让旧 DONE 代表新提交通过，本设计不满足且不应偷偷满足；那是另一种任务验收重认证流程。本次只补白名单任务内的终态 Finding 维护。本文“活跃任务”仅是已确认白名单 IMPLEMENTING / VERIFYING / REVIEWING 的简称，不表示允许所有未完成任务。

## 4. 必须维持的不变量

1. 原 RED、历次 GREEN、闭环回执及**已提交**审计事件原始字节不修改、不删除、不改名冒充新执行。未提交事务失败时，按 §8.2 和既有 publication abort 规则，仅凭已确认的事务身份撤销本次创建的事件文件及其他本次事务产物；这不授权删除任何已提交事件、历史回执或未知对象。身份不足时明确保留 partial/recovery required，不以路径同名推定可删除。
2. Finding id/task_id/category/severity/target/scenario/test/regression_test.path、RED 引用、原 confirmed_at/verified_at、fix、既有 critical 审批字段与生命周期状态均不变。verified_at 永远表示原验证时刻；当前有效性由当前 GREEN、当前闭环与维护事件共同证明，不通过更新时间冒充重新验证。
3. 当前 GREEN 必须是当前 HEAD/workspace 下真实成功的同一 Finding/测试证明；批次每一成员也必须当前、成功、真实执行且满足当前 required_tests。
4. 历史 RED 只能作为过去复现的事实，不算当前覆盖或当前失败证明。每个历史回执 before == after 仍必须成立。
5. 缺失历史 RED、HEAD 无法解析、来源不清、任务/测试不匹配，一律拒绝；不能运行已修复测试再称其为 RED。
6. critical related 审批保持 TASK-118 的强制要求；维护授权与 related 审批是两种事实，互不推导。
7. 维护成功不等于审查 PASS、Gate、DONE 或当前任务全部义务已更新。
8. 一次维护的写集合仅包含选中 Finding、新审计事件，以及**仅首次该目录缺失时、仅固定的 `.harness/proof-maintenance` 单级目录**。目录按 §8.2 作为同一 publication 的 owned mkdir 成员；后续目录已存在时只写 Finding 和新事件，不把已有目录列为本次创建对象。读到的任务/impact/审批/所有历史证明均为预期源，不在写集合。

## 5. 提议的操作者流程

新增独立命令，而非悄悄扩大旧 `finding refresh-proof` 的 FIXED 语义。

示意接口（尚未实现）：

```text
harness finding maintain-proof FND-nnn \
  --green <exact-current-green.json> \
  --evidence <closure-a.json> [--evidence <closure-b.json> ...] \
  --dry-run --json

harness finding maintain-proof FND-nnn \
  --operation-id <preview-operation-id> \
  --green <same-green> --evidence <same-closure-refs...> \
  --plan-hash <preview-sha256> --decision <selected-user-decision> --apply
```

- 单回执输入恰好 1 个 closure；批次 2–64；原 Finding 类型决定输入类型，混用/重复拒绝。引用先按现有 no-follow/身份规则解析为规范文件名；同一规范文件的多种拼写仍报重复，不能先去重再接受。
- 批次无序输入在校验重复之后，按规范文件名的 UTF-8 字节升序形成规范 `(ref, raw_sha256)` 列表。preview、授权、存储、事件、幂等键均使用这一个顺序；参数顺序变化不构成另一套证明。整组闭环一次替换，禁止逐成员修改或旧新集合拼接。
- 先收集新证明，再预览；预览不写 Finding/审计/计划文件，只返回可审阅的规范计划、其摘要及新 operation_id（32 位小写十六进制）。同次 apply 必须显式携带这组身份。重新生成 operation_id 属于新请求，不是旧请求重试。
- 维护读取当前可信源，不要求先构造完整可通过的 Context。旧证明不新鲜是允许修复的目标，但损坏/越界/缺失/身份变化不是允许跳过的输入。
- 原生 Decision 仍由用户选择接受；命令自己不提议后自动接受，也不从本设计的批准推导每次运行授权。
- **首次发布准入**：每次授权精确绑定 operation_id、当前 task/Finding、维护前 Finding 原始字节 SHA256、原证明来源、目标 HEAD/workspace、新 GREEN/规范闭环列表、当前 required_tests 摘要、整个测试文件摘要、维护原因和 preview hash。计划摘要不包含将来才生成的 accepted Decision 原始字节摘要，避免授权文档自引用；accepted Decision 必须反向绑定该计划摘要。首次发布前任何绑定输入变化须重新预览与接受。
- **成功重试准入另见 §8.1**：先判定同一 operation 是否已由当前 Finding 最新事件提交，不能先用维护前 Finding 哈希检查已改变的当前 Finding，也不能要求从发布后 Finding 重新生成同一个旧 preview。
- 维护命令不增加 `--critical-related-approved` 捷径。既有有效 critical related 审批原样沿用，既不重写，也不按新回执摘要重新绑定。缺失或无效时拒绝；取得批准需要独立受控流程，本命令及来源注册均不得补写 closure 审批字段。

## 6. 历史来源注册与跨 HEAD 验证

### 6.1 为什么需要来源注册

老回执通常只有 commit/workspace/subject/test/执行结果，没有采集时的回归文件源码摘要。仅令验证器使用“回执自称的 commit”不足以建立可信来源；也不能凭测试节点名相同就宣称断言语义没变。

首次维护：
- 从当前选中 Finding 的原始文档和现有 RED/GREEN/闭环引用定位历史，不接受操作者另选一个 RED。
- 保存旧 Finding 原始快照和所有历史回执原始字节摘要、采集 HEAD/workspace、subject/test/实际执行事实。
- 用户在精确维护授权中审阅、确认这个历史来源及当前同路径测试仍覆盖该场景；这是显式旧数据准入，不是假定已有防篡改时间戳。
- 当前测试文件的摘要被预览与授权绑定：从 `regression_test.path` 的第一个 `::` 前取仓库内文件路径，校验边界并 no-follow 读取**整个文件的原始字节**后计算 SHA256，包含该文件所有测试、导入及空白，不使用节点名摘要、AST 归一化或函数切片。测试节点重命名/替换或 Finding 语义变化不属于维护；拒绝并交给独立任务设计，不修改原 RED/test。

每个 RED/旧 GREEN 仍验证 schema、原始 before/after 一致、结果/实际执行、同 Finding/test、任务字段（存在时必须匹配）以及引用摘要。RED 使用注册的 origin_head/origin_workspace，而非当前 HEAD；不能自适应任意输入 HEAD。

跨版本还要求历史来源 HEAD 可解析为本仓库提交，且 `git merge-base --is-ancestor <origin_head> <current_head>` 成功；**允许两个 HEAD 完全相同，不要求严格祖先**。同 HEAD 的产品或暂存变化仍属于合法目标。不支持无法证明的 shallow history、rebase 后不相干祖先或分支分叉。只读 Git 查询，无 checkout、fetch 或旧树执行。首次 legacy 来源因缺乏密码学认证，安全边界仍是本地受信维护者+明确用户审阅；本方案不声称能识别有权限改全套本地账本的攻击者。

后续维护：来源注册与首个审计摘要不可变，沿事件链验证。每次新 GREEN 的当前整个测试文件摘要进入该次授权；前后文件字节变动（包括同文件其他节点的变化）需在新的授权中明确披露并审阅，不能从同一 node id 推导语义等价。仍禁止节点重绑定。

### 6.2 旧数据与普通路径

- 没有新来源注册/事件的 Finding 继续走旧验证；不自动 grandfather、不改变已归档旧文档。
- 只有完整、可验证的新维护链允许“该 Finding 的注册历史 RED”按来源版本读取。
- 新当前 GREEN、当前闭环证明及所有普通回执仍使用现有 current_head/current_workspace 校验，不能通过历史验证帮助函数转为历史模式。
- 维护期间发现旧 critical related 闭环缺批准，不登记为合法历史闭环；拒绝并报告明确原因，不借来源注册洗白它。

## 7. 数据与审计事件

### 7.1 事件存放与读取边界

事件固定存于 `.harness/proof-maintenance/<operation_id>.json`，operation_id 严格为 32 位小写十六进制。Finding 中只接受 `proof-maintenance/<operation_id>.json` 这一规范相对引用；拒绝绝对路径、`..`、多级目录、替代后缀、软链接及越界规范结果。

**禁止放进 `.harness/evidence/*.json`，禁止为便利而给事件伪造 evidence schema 的 type/command/exit_code。** 通用 `ARTIFACT_PATTERNS['evidence']`、`project_evidence` 扫描规则不变；维护事件不进入该扫描，也不经 `evidence_path` 定位。事件使用独立维护 schema 与专用、受边界限制的引用解析器。

Context 从当前 Finding 的明确事件引用构造受限依赖：来源清单记录这些确切文件的原始字节摘要和新 schema 版本。**精确路径限制仅作用于 proof-maintenance 命名空间，是对既有 Context 允许集的受限追加，不是替换整个允许集。** 既有 `evidence/*.json` 成员规则及其他合法 canonical/resource 规则保持不变；历史回执仍在 evidence 边界内按既有规则读取，不因此获得该目录之外的权限。不对 proof-maintenance 目录做递归/通配扫描，不给整个目录读取豁免。读取过程中 Finding/引用/事件发生变化仍报陈旧或完整性错误。未引用事件不被当作证据或有效历史；针对相同 operation_id 的 apply 仍检查目标路径，遇到已存在但未正确引用的事件交给部分发布/恢复处理，不覆盖采用。

### 7.2 Finding 引用与 GREEN 历史链

提议在 Finding 加 `proof_maintenance`，明确版本 1、固定 origin 元数据及按序追加事件引用/原始字节摘要。新事件覆盖闭环证明变化与来源绑定。原 `green_evidence_history` 必须严格保留既有链规则：
- 输入数组相邻项 `left.current == right.previous`；非空时最后一项 `current == regression_test.green_evidence`。输入链不满足即拒绝，不借维护修复。
- GREEN 引用改变时，追加且只追加一项 `{previous: 原 green_evidence, current: 新规范 GREEN 引用, refreshed_at: 本次维护时间}`，再更新当前 GREEN；所有旧项原样保留。
- GREEN 引用未改变而仅闭环集合更新时，不向 GREEN 链追加自环项；通过新维护事件记录闭环变化。
- 输出再次验证全链连接及末项匹配。回执原始字节改变但路径相同视为替换/篡改，不得当成“同 GREEN”或合法历史刷新。

闭环单引用或批次集合按 §5 的规范形式一次性替换；批次始终存规范顺序完整列表。旧闭环完整集合保存在事件中，不允许部分替换；幂等比较与输出无关乎调用参数顺序。

### 7.3 不可变事件

每个新的不可变事件包含：
- schema/version、operation_id、sequence、previous-event 摘要（首事件为空）。
- task/Finding、原 Finding raw SHA、发布后 Finding payload SHA、原状态与不变字段摘要。
- 首事件的旧 Finding 原始快照、注册历史来源；后续指回首事件，不能重选 origin。
- 原/新 GREEN、原/新闭环引用、每份字节 SHA、采集 HEAD/workspace、当前 required_tests 摘要、当前测试源码摘要。
- 用户 selected Decision 精确引用及当时字节摘要，preview hash、原因、维护时间。
- §8.1 定义的成功重试键及其完整规范输入。该键包含维护操作身份与新证明，不以维护后当前 Finding 等于维护前字节为前提。

事件不存合成的 test_execution；真正执行事实仍只在原生测试回执中。事件使用独立维护 schema 并位于 §7.1 的专用目录，不冒充测试或 build 回执，不进入 evidence JSON 扫描。

避免循环摘要：事件中的发布后 Finding payload SHA 按移除新事件 `sha256` 字段的规范投影计算；事件文件先形成规范字节摘要，再写入 Finding 新事件引用。Gate 使用同一投影规则复算。不能把自身最终事件摘要包含在被该事件摘要覆盖的输出摘要中。

来源/事件只是应用级防错与可审计关联，不等同签名或外部不可篡改存证。版本/字段集严格校验，未知版本拒绝。

## 8. 安全读取、原子性与失败规则

复用已有 source_access no-follow 快照、canonical 去重、目录设备号/inode 和 publication owner，不另建宽松读取器。

- 先拿原有发布锁并拒绝未知 pending；读取当前任务、选中 Finding、impact、Decision、全部历史/新回执快照。
- 复用批次预检：原始拼写先 no-follow，规范名与原快照字节/身份相同；批次 2–64、单份 4MiB、合计 16MiB 规则不改。
- **已确认的预算**：原 Finding 至多 1MiB，单事件至多 4MiB，最多 64 次维护；一次验证的去重历史载荷合计至多 32MiB。现有闭环批次的单份 4MiB、合计 16MiB 限制不变。超限只明确拒绝，不截断、不删除、不压缩替换、不放行。预算确认不构成实施或运行时维护授权；后续归档/压缩另行设计。
- 在 stage 前及 publish callback 重读所有输入，检查工作区、原始字节、receipt inode/目录身份、namespace 和当前 required 集/授权未变。
- 原子发布 selected Finding + 新事件；首次规范目录创建也是同一次事务的显式写集合成员，详见 §8.2。expected sources 指定所有被写旧字节、新事件不存在以及目录的预期缺失或已固定身份。发布不修改任务状态、impact、Decision 或旧回执。
- 复用既有 rollback/partial-conflict 语义。冲突拒绝、完整回滚或明确保留待恢复结果；不删除未知文件，不用 copy-delete 替代协议。
- 成功后的重试使用下面的独立分支；不得复用首次发布的“当前 Finding == 维护前字节”检查作为重试前置条件。

### 8.1 成功后幂等重试：先识别已提交，再判断首次准入

规范重试键 `retry_key = SHA256(canonical_json(key_input))`，输入固定为：协议版本、operation_id、task_id、Finding id、目标 HEAD/workspace、GREEN 的规范 `(ref, raw_sha256)`、原证明种类与规范完整闭环列表、selected Decision 的 id/选项/accepted 原始字节摘要、原 preview hash、required_tests 摘要、整个回归测试文件字节摘要。Decision 的原始字节摘要在其接受后计算；preview 只绑定 §5 的预授权输入，因此没有 Decision 自身摘要循环。

在同一发布锁内依以下顺序执行：
1. 解析并验证请求、规范引用与当前任务/工作区，读取 Finding 最新维护事件；不先把旧 preview 的 before-Finding 哈希与当前文档比较。
2. 若最新事件 operation_id 与请求相同，走**已提交重试**分支：复算请求重试键并与该事件相等，验证事件链/事件原始摘要/已提交 Finding 的规范输出投影；重新确认当前 GREEN、当前闭环、required_tests、整个测试文件与新鲜度及已记录授权事实仍满足。旧 preview 中的维护前 Finding 哈希只与已提交事件所保存的原始快照核对，**不与当前 Finding 相等比较**。
3. 上述全部成立则返回已提交 operation 的同一结果；不发布任何文件、不增加事件、不更新时间或 GREEN 链。仅调换闭环参数顺序仍得到同一结果。
4. 若同一 operation_id 的键不符、当前 Finding 不是该事件输出、Decision 字节变化、新证明/required 集/工作区变化，拒绝请求或输入漂移；不能以“幂等”跳过重新校验。仅 Decision 文件当前字节变化导致拒绝重试，不追溯改变旧事件曾获授权这一历史事实。
5. 若该 operation 已存在但不是 Finding 最新事件，或目标事件路径存在却没有一致的已提交 Finding 引用，不当作新请求覆盖，不回退到旧证明；明确拒绝或转既有部分发布恢复。
6. 只有 operation 尚未提交且没有冲突的请求进入**首次发布**分支：这时才要求当前 Finding 原始 SHA 等于 preview 的 before-Finding SHA，且 Decision 当前 accepted/selected/未 supersede、精确绑定原 preview；然后执行 stage/publish。

该分支不要求重新生成发布前 preview，保留首次授权的严格源绑定，同时允许成功后使用原 operation_id/preview/Decision/证明进行安全重试。旧操作已不再是最新操作时，不承诺历史回放式成功。

### 8.2 首次规范目录：同一次 publication 的 owned mkdir

`.harness/proof-maintenance` 必须由**同一次 publication 事务内的 owned、no-follow mkdir** 创建，和 Finding 更新、事件文件处于同一写集合、同一提交/回滚边界；不得在事务外先 mkdir，也不得把 stage 内目录创建误认为规范目录已存在。该目录本身为符号链接时明确拒绝。

现有普通文件 publication 以 `create=False` 打开规范父目录，尚不具备这里要求的规范目录成员语义。因此本条是必须补齐的发布能力要求，不是声称现有 `stage()/publish()` 已自动支持它：
- 目录缺失时，声明一个仅针对该固定单级目录的 mkdir 成员；固定已存在的 `.harness` 父目录 fd/身份，no-follow、no-replace 地创建，记录可恢复的意图与创建结果/设备号/inode，按原发布 durability 约定同步后才发布其下事件。
- 目录已存在时，只接受 no-follow 验证的真实目录并固定其身份；将其作为预期源依赖，不把它误认成本次创建对象。文件或其他类型、软链接、路径/身份漂移一律拒绝。
- 新建目录、Finding、事件必须属于同一可恢复事务；不允许先独立提交一个“空目录初始化事务”，再发布 Finding/事件。preview/dry-run 不创建规范目录。
- 回滚先按原事务身份恢复 Finding、移除本次发布的事件，再仅移除**本事务创建、身份已确认且为空**的目录；预先存在的目录永不因本次回滚移除。未知对象、未登记成员或无法确认创建身份时 fail closed，报告 partial/recovery required，不递归清空、不删除未知内容。
- 覆盖首次目录创建前后、创建与持久确认之间、事件/Finding 发布中及提交前后的故障与进程中断。若创建发生但持久身份不足以安全认领，按既有不确定恢复原则拒绝，不靠“同名且为空”推定所有权。
- 必要的 publication/journal/recovery 修改仅服务这一明确的目录成员及完整事务语义；不得为此隐式引入 GC、通用目录迁移服务或放宽旧普通文件恢复规则。若现有协议无法在该边界内表达，须停止并补充设计审查，不能改成事务外 mkdir 的绕行实现。

## 9. Gate、Context 与新鲜度

新建一个领域内部“维护链验证”入口，CLI 维护与 Gate 共用，不修改泛用 validate_evidence 默认语义。

Gate 按 Finding **互斥分流，而不是给旧 RED 检查追加一层检查**：
1. 验证 Finding 基础 schema、状态、同任务与单/批次互斥格式。
2. **不存在 `proof_maintenance` 字段**：完整保留原 RED/当前 GREEN/闭环校验路径及旧错误语义。
3. **存在 `proof_maintenance` 字段**（包括畸形/空值）：转入新维护链入口，**不先执行旧 `finding_proof(red, current_head, ...)`**。新入口替代该 Finding 的旧生命周期证明校验；坏字段直接拒绝，不得回落旧分支。验证 origin/事件链、原始摘要、不变字段、授权记录与历史载荷；历史 RED 仅以其注册的 origin HEAD/workspace 校验。
4. 新入口必须继续在当前 HEAD/workspace 校验精确 GREEN 的真实成功及 Finding/test 绑定，并执行原单/批次闭环验证、当前 required_tests 和 critical related 审批；这些规则不是被跳过，而是由新入口调用同一既有验证器重新检查。每次重新打开证明，不信任事件覆盖汇总。
5. 维护字段有无只控制历史来源的验证方式，不改变当前 GREEN/闭环的新鲜度。每个 Finding 只执行所选的一条路径，该路径必须完整成功，才算当前有效；绝不要求已维护 Finding 再通过旧 current-HEAD RED 路径。新维护不能让其他过期 REQ/INV/Plan/build 自动有效。

历史 Decision 的有效性分两层：维护 apply 时必须当前 accepted/selected/未 supersede 且精确绑定；已提交事件的授权属于当时的审计事实，Gate 验证原授权快照摘要及选择事实。后续普通 supersede 不追溯伪造未授权历史，也不等于继续授权另一轮维护。需撤销已发布证明时应显式设计独立撤销机制，不把旧 Decision 状态变化含糊解释为撤销。

Context 通用证据扫描继续只处理 `evidence/*.json`：旧 RED 在那里被投影为 STALE 是合法结果，不在该收集步骤强制失败；INVALID/MISSING 仍中断。独立事件必须存于 §7.1 的 `proof-maintenance/`，不交给 project_evidence，不向 evidence schema 增加“接受任意维护 JSON”的例外。

Context 另按 Finding 上明确引用、使用维护 schema 读取事件；其来源清单覆盖新 schema、确切事件路径与注册的历史回执。冻结 scope 对 **proof-maintenance 命名空间** 仅追加明确事件路径；既有 evidence JSON 成员规则、其他 canonical/resource 允许规则不替换、不扩大。注册的历史回执不得因事件引用而获得 evidence 目录之外的读取权限。原始摘要/坏授权/缺失/篡改拒绝；后续 Gate 使用 §9 的替代分支校验注册历史 RED 与当前证明，新证明过期仍拒绝，不把错误吞成成功。按现有冷启动 preload 模式处理可信模块导入，不能增加缓存或全目录读取豁免。

维护改变控制面输入，因此旧 Context 必须重建；原 Gate 结论也不能作为维护后的 Gate。当前任务仍需正常 REVIEWING -> Gate；维护命令不写 review/gate 字段。

## 10. 兼容与验证清单

必须先测试再实现：
- 同 HEAD workspace 变化、只暂存、HEAD 前进后可显式维护；`origin_head == current_head` 通过非严格祖先准入；注册历史 RED 保留其原版本，不能变成当前证明。
- GREEN 必须当前且真实；旧 GREEN/覆盖不足/失败/跳过或不完整执行均拒绝。
- 无注册却跨 HEAD、来源 RED 被替换/缺失、任务/测试混淆、祖先不可解析/非祖先均拒绝。
- 无授权、错误 task/Finding/preview/new-ref/测试摘要、已 supersede 的未执行授权拒绝。
- critical 维护不推导审批；major 兼容，单/批次格式不互相迁移。
- 旧 single/FIXED refresh-proof 与历史无维护字段路径的原行为不变；本次不扩大诊断类。
- 保持状态与原 verified_at/confirmed_at、不变字段、既有审批、原 RED/所有历史 inode/字节；GREEN 历史相邻连接及末项匹配必须输入/输出都满足，原链断裂拒绝、仅闭环变动不造 GREEN 自环；新事件链断裂/循环/重排/缺失/替换均拒绝。
- 固定同一 operation_id 和其余绑定输入，批次参数逆序但相同规范成员产生相同规范计划/重试键；另一次 dry-run 生成的新 operation_id 不是同一计划。重复拼写仍拒绝；新闭环整体替换，无旧新拼接中间态。
- 并发修改 Finding/impact/授权/收据/工作区，逐点中断、回滚、partial；成功后以原 operation/preview 重试时维护前 Finding 哈希已不等于当前文档也可返回同一结果，但仅最新已提交事件可重试；错误键/Decision 摘要/后续操作/发布后文档漂移拒绝。
- 有效独立事件不会进入 evidence 扫描；只经 Finding 的精确事件引用读入 Context。把独立 schema 事件错误放入 evidence 时仍保留原 CONTEXT_SCHEMA_INVALID 拒绝，而不是修改扫描器放行；未引用事件不增加读取权限。维护后的 native Context 冷进程/热字节码、自托管包路径可完整读取；未声明控制文件和同一缓存直接读取仍拒绝。
- 跨 HEAD 的维护 Finding 通过替代 RED 路径；用探针确认不调用旧 current-HEAD RED 检查。无维护字段 Finding 的原 HEAD 拒绝保持；畸形维护字段不能降级到旧路径。
- required_tests 追加后必须新闭环覆盖；其他任务义务仍能独立阻塞 Gate。
- 逐项测试 IMPLEMENTING/VERIFYING/REVIEWING 白名单与 REPRODUCING/FIXING/BLOCKED/GATING/CONVERGED/DONE 等非白名单、归档、跨任务拒绝；不把“非 DONE”当允许条件，不制造新状态转移。
- 回归文件仅更改另一个节点或空白也改变整个文件摘要并要求新的预览授权；不只看 node id；节点重命名拒绝。各项预算边界与 +1 超限拒绝，不截断或删除。
- 首次维护无事件目录时同事务 owned mkdir 成功；dry-run 不创建；目录软链接/文件替代/创建后身份漂移拒绝；预先存在的合法目录不被回滚删除。故障/kill 矩阵证明目录、Finding、事件同事务提交/回滚；未知成员或身份不确定保留并明确拒绝，不递归删除。
- 精确授权只限制 proof-maintenance 路径：现有合法 `evidence/*.json` 仍可读，未引用事件及 evidence 之外的伪历史引用仍拒绝，不替换整个 Context 允许集。

原生最小批次按 validator、refresh/maintenance、CLI/Gate、Context 分组串行；不跑整仓，不改旧回执，不把 synthetic unit inputs 当原生执行证明。独立审查、Gate、DONE 仍独立进行。

## 11. 预计修改面与实施前停点

预计：新维护 owner/历史验证入口、CLI/controlplane、小范围 Gate 分流、Finding 与新事件 schema、Context 的精确读取/资源登记、publication/journal/recovery 为固定规范目录补齐 owned mkdir 同事务成员语义、对应故障/kill 测试与操作说明。这项发布支持尚未实现，不得藏在 stage 的临时目录创建中。旧 FIXED owner 尽量不动；不把 task/Plan/REQ/INV 维护并入接口。

需要本设计批准后才写实现计划并建立独立实现任务。若实现必须扩大任务状态支持、跨归档操作、旧数据自动迁移或全局新鲜度语义，必须停止重新设计，不能用“顺手修复”扩大范围。

## 12. 审查处置、两项决定与全文批准边界

已补足规则：
- 事件目录固定为 `proof-maintenance/<operation_id>.json`，不进入通用 evidence JSON 扫描；Context 按明确引用与维护 schema 读取。
- 首次准入与成功重试分离，重试键不依赖维护前 Finding 仍是当前字节；明确只处理最新已提交 operation。
- Gate 新维护链路径替代旧 current-HEAD RED 校验，不是附加调用；当前 GREEN/闭环保持严格验证。
- GREEN 链连接/末项约束、闭环整组规范顺序、非严格祖先、verified_at 不变、原 critical 审批不改不重绑、整个回归文件字节摘要均已钉明。
- v3 补齐 §8.2：首次目录 owned、no-follow mkdir 属于 Finding/事件的同次 publication、同一回滚；拒绝目录软链接与事务外 mkdir。明确这是现有文件 publication 尚缺的能力要求，而非已有行为。
- v3 澄清：精确路径只约束新增 proof-maintenance 命名空间，不替换原 Context 允许集；evidence JSON 成员规则保持，历史回执不获 evidence 外额外权限。
- v4 统一 §4 不变量 1、8 与 §8.2：仅首次固定规范目录进入同事务创建写集合；不删除约束针对已提交事件，未提交本次创建仅依确认的事务身份回滚，不影响任何历史回执或已提交事件。

v5 仅记录以下两项已确认决定，不新增范围、不更改以上已闭合规则：
1. 任务状态只允许 IMPLEMENTING、VERIFYING、REVIEWING；其他非白名单值一律拒绝。
2. 预算为 Finding 1MiB、单事件 4MiB、最多 64 次维护、一次验证的去重历史载荷 32MiB，超限只拒绝。现有闭环批次单份 4MiB/合计 16MiB 不变。

完整设计仍待用户在 v5 落盘后另以一句话批准；该句话才是设计批准。此前两项决定及各轮评审均不代替它。本轮不编写实现计划、不建立实现任务。全文批准之后才写独立实施计划，并另建实现任务；沿用 §10 测试清单及 §8.2 停点，现有 publication 表达不了同事务 owned mkdir 时停止并回到设计审查。实现阶段仍不运行真实 Finding 维护、不写 Gate 或 DONE、不激活存储。

当前无源码/真实任务变更，只有 /tmp 下的诊断与本草案；这不是稳定存储激活/删除许可，也不是对任一 Finding 的运行时维护批准。
