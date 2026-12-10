# 终态 Finding 维护：结构化授权补充设计 v1（待审查、待批准）

## 0. 状态与批准边界

用户已接受“维护专用结构化 grant”选型，尚未批准本补充全文。字段名、规范预览结构和审批复用方式是作者本轮提出的设计选择，不冒称用户已逐项确认。

本补充只填 TASK-120 P-003/P-005 的精确授权表达缺口，以及历史 critical related 审批复用边界。当前任务仍 IMPLEMENTING，P-003 IN_PROGRESS；没有源码实现、原生 Plan/契约/Decision 修改或运行授权。全文批准后，还需更新并审查实施计划/声明修改面；不能直接跳到实现。

冻结对象不修改：
- v5：`2026-11-02-terminal-proof-maintenance-design.md`，SHA256 `a7b8cdfd8e227797a541891c77db50eb7a2cdbf148f040c6c336abe63ee9d711`。
- 目录补充 v3：`2026-11-02-owned-directory-publication-supplement.md`，SHA256 `12e221ddfa5ddbb89090f2b1efd7aec33f2aa9e74fb2cb952fc1fffdcdd0f1e1`。
- 计划 v3：`../plans/2026-11-02-terminal-proof-maintenance-v3.md`，SHA256 `2c2bbbccf23329f64585423fd2da8568d8c5148f18cd5ec777f5a8bedbc6e0bf`。

本补充不改变这三个对象既有的批准主体或历史状态文字，也不借其批准推导一次维护的授权。

## 1. 事实、目标与备选

原生 Decision 已有 selected-option、用户接受、supersede 和索引发布；选项只允许 id/description、test_scope_authorization、storage_authorization。后两者操作集分别为测试范围迁移与存储操作，不能借用授权维护。文字 scope/context 能存信息，但没有获批的机器维护协议。事件中 Decision 原始字节 SHA 只固定载体，不能独立证明其授权内容。

目标：从用户实际选中的维护专用结构中验证完整预览；历史链从当时 accepted 快照恢复这个同一结构。保留旧 Decision 和其他授权类型兼容性，不新增通用授权服务。

备选：
1. **结构化选项字段，用户已选。** 模仿现有 typed grant，扩展封闭 Decision Schema；字段可审阅，绑定可逐项验证，改动面明确。
2. 文字字段中的严格编码。可不加 Schema 字段，但仍需新增版本/解析协议，审阅不直观；未选，不作为回退。

不做：新状态机、自动接受、critical 审批补批、历史 Gate 重认证、REQ/INV/Plan 关联维护、归档读取/扫描、存储操作、发布协议扩展、撤销机制。已有14项旧关联阻塞不处理。

## 2. 选项载体与唯一授权来源

Decision 的 `options[]` 新增可选字段 `proof_maintenance_authorization`；保留旧两个可选字段和未携带此字段的旧记录。新字段只在以下 grant 中有意义，不修改顶层 Decision 生命周期。

严格结构：

```text
proof_maintenance_authorization = {
  version: 1,
  operation: "MAINTAIN_TERMINAL_PROOF",
  preview: PreviewV1,
  preview_sha256: "sha256:<64lowerhex>"
}
```

字段集封闭、全部必填、版本/操作固定。`preview_sha256 = SHA256(canonical_json(preview))`，使用 P-002 已确定的有限 JSON、排序键、紧凑 UTF-8 编码。字符串不 trim、不 Unicode 归一化；拒绝重复键、非有限数、类型混淆、未知字段、换行尾缀伪摘要。wire Schema 与领域语义均校验。

只有 `selected.option` 对应选项中的该字段可授权。未选选项、recommendation、description/scope/context、设计批准、旧任务 Decision、相同摘要的其他授权类型均无权。选中选项若同时携带另外两类结构化授权，维护 owner 拒绝该混合选项；不修改其他领域对其选项的政策。

本版维护专用 Decision 的 `constraints` 必须为空数组：既不忽略未知的限制，也不新增自然语言约束解释器。需要额外机器约束时，应补审 typed 结构后重新预览、选择接受；不把 scope/context 中的文字解析为权限扩张。此规则仅由维护 owner 对其消费的 Decision 执行，不改变其他领域或普通 Decision 的 Schema 兼容性。

预览不包含 Decision id、选项 id、accepted_at 或 accepted 原始字节 SHA：用户可先预览，再用原生 `decision propose --file` 和独立的用户选择接受。文件路由已有能力承载合法选项，不改造通用 propose/accept API，不添加维护命令自动提议/接受能力。

## 3. PreviewV1 的封闭输入

`preview` 是完整可审阅的规范对象，不是只存一个不透明摘要。键固定如下；不把 publication 候选 inode、内部 publication_id、维护时间或将来事件 SHA 放入预授权内容。

| 键 | 精确含义 |
|---|---|
| version | 整数1；不是布尔值 |
| operation_id | 本轮32位小写十六进制操作身份 |
| task_id / finding_id / finding_status | 当前同任务 adversarial Finding，状态 VERIFIED 或 CLOSED；类别和其余不变字段由原快照与不变投影约束 |
| before_finding_sha256 | 本轮维护前 Finding 完整原始字节摘要，不是语义 YAML 摘要 |
| immutable_finding_sha256 | P-003 不变投影的规范摘要，包含审批值及未知旧字段 |
| origin | 固定 `{operation_id, finding_sha256}`；首次为本轮身份/原始 Finding SHA，后续严格等于首事件的 origin |
| prior_events | 本轮之前的完整有序 `{ref,sha256}` 前缀；首次空数组，后续严格等于维护前 Finding 的引用，不枚举发现事件 |
| registered_receipts | 首次来源注册的完整规范事实清单；后续原样复用首事件清单，不能重新注册 RED |
| old_green / new_green | 完整 `{ref,sha256,head,workspace}` 描述，分别绑定本轮前后真实 GREEN |
| proof_kind | 原 Finding 的 single 或 batch，不允许迁移 |
| old_closure / new_closure | 各自完整、规范顺序的回执描述列表，不能只列变化项 |
| target_head / target_workspace | 本轮目标真实 HEAD 和工作区指纹；新 GREEN/新闭环均严格匹配 |
| required_tests / required_tests_sha256 | 当前 impact 的完整非空 required_tests 集，UTF-8 字节排序、拒绝重复，及规范数组摘要 |
| regression_test | 原 Finding 的完整原始节点字符串，不改名、不重绑定 |
| regression_file_sha256 | 第一个 `::` 前的仓库内文件，经 no-follow 后整个原始文件字节摘要 |
| previous_regression_file_sha256 | 首次 null；后续为上一事件已授权预览的整文件摘要，用于明确披露源码变化 |
| reason | 原始非空白字符串，原样保留；只改原因也改变预览摘要 |
| source_review | 固定 `{legacy_sources_and_scenario_confirmed: true, current_test_scenario_confirmed: true}`；用户接受包含这些声明的选项才表示审阅确认，不由命令自动接受 |

来源描述使用已实现事件 Schema 的 receipt/registered_receipt 字段语义与边界；不授权任意路径。注册清单以规范 ref 的 UTF-8 顺序唯一列出原 Finding 明确引用的 RED、全部既有 GREEN 链节点和当前旧闭环成员。一个原始文件被多角色使用时只列一次，角色引用另行逐个验证；RED/GREEN 结果冲突、规范/物理别名或不允许的重复输入拒绝。清单不得遗漏已引用源，也不得夹带无关源。

后续操作的新/旧 GREEN 与闭环由每一已授权事件逐步 pin 原始字节；不是把新来源添加到首次注册清单。验证完整前缀及各步新证明，才允许把上一轮当前证明当成这一轮历史。`registered_receipts` 的逐份 subject/test/实际执行摘要不是合成的 test_execution。

闭环清单沿用1或2–64规则、4MiB/成员与16MiB/集合；校验 canonical/物理重复之后再排序。`required_tests` 集不做路径修复或含糊等价转换；新闭环仍调用原验证器检查实际覆盖。旧 batch 在 Finding 原始快照中的顺序不重写，规范集合比较不等于修改其历史原字节。

本轮整文件摘要不证明旧测试源码与现源码语义相同；`source_review` 是显式 legacy 准入与场景审阅声明，信任边界仍为受信本地维护者+明确用户审阅，不是密码学时间戳或针对全账本改写者的认证。

## 4. 从事件与 accepted 快照复算授权

事件继续使用现有独立 Schema：accepted Decision 原始快照已存在于 `decision.raw_base64`，无需给事件加重复 preview/grant 字段，也不改变 v5 的固定 key_input。

历史验证顺序：
1. 先验证有界事件字节、独立 Schema、引用/SHA/顺序、原 Finding 快照及完整语义重放。没有公开全局 HEAD 豁免。
2. 解码事件内 Decision 原始快照；其原文已随完整事件计入历史预算，具体去重/解码上限见 §7。严格 UTF-8、无重复映射键，校验 Decision Schema，不从当前文件替换旧快照。
3. 校验快照 id/task 与事件一致、status 为 ACCEPTED、accepted_at 为非空字符串、superseded_by 为 null，selected.decided_by 为 user，selected.source 与当时推荐/选择关系合法，选项存在且正是事件记录选项。仅模式有效不等于维护有权。
4. 只读取该选项的维护 grant，重算完整预览 SHA，等于其声明值及事件 key_input.preview_sha256。Decision 原字节 SHA 必须同时匹配事件 decision 与 key_input.decision。
5. 从经过验证的 before-Finding/事件/注册清单和真实回执重建 PreviewV1 的对应事实；逐字段相等。不变投影/旧新证明/原始 Finding SHA/节点/原始 reason/目标版本/来源链均不得只信任 grant 自报。
6. required_tests 数组复算其 SHA，并等于当时事件 key_input 的摘要；regression_file_sha256 等于同一 key_input。后续 previous_regression_file_sha256 必须等于前一 accepted 预览中的摘要；首事件必须 null。历史所声明的源码/required 集通过当时 grant 固定，但不读取或执行旧树来伪造“重新测得”的历史事实。
7. 对事件当轮新 GREEN/闭环以该轮 pin 的 HEAD/workspace 逐份验证真实成功；GREEN 还须绑定相同 Finding/test，闭环沿用原验证器的主体语义，不把合法通用闭环回执强制变成 Finding 专属回执。单/批次闭环调用原验证器，使用当轮 grant 明确绑定的 required_tests；因此后续重放能复算已维护轮次的当时覆盖，而非套用最新 impact。
8. 验证全部事件后重查原始字节和身份；篡改、遗漏、别名、断链、预算超限一律拒绝，不降级到旧路径。

首个 legacy 来源没有 accepted 维护前历史 impact 的可信快照。按 v5 §6.1，它作为被用户明确审阅的原始缺陷/执行来源准入，而不是重认证任意过去 Gate。旧闭环仍须原始字节、实际成功执行、scope/批次类型与原 critical 审批合法；不得宣称已还原当年完整 required_tests。当前闭环覆盖和每一已维护轮次的声明集覆盖必须可复算，不能用 legacy 声明替代。**此区分是本补充提出的明确解释，需随全文审查批准；若验收要求重认证首个 legacy 闭环当年的完整 required 集，则本结构不足，须另行设计历史 impact 来源，不得在实现时自行略过或捏造。**

## 5. 当前 apply、历史 Gate、成功重试是三种检查

**首次 apply**：在既有 publication 锁内验证当前同任务状态白名单、Decision 当前 ACCEPTED/selected/未 supersede；读取明确 id 的原始记录及索引，核对真实 raw SHA、索引状态/任务/supersession 和实际解析记录一致。只读/快照复用不免除源身份检查。预览所有当前可测输入重新计算，包括 before-Finding、HEAD/工作区、impact required 集、整文件、全部输入字节和 grant；发布前/回调再查，漂移拒绝。此阶段不能把“索引有效”或“selected 是 user”单独当授权。

**已提交历史验证**：验证当时 accepted 快照及选项/预览/来源绑定，不要求当前 Decision 文件仍 ACCEPTED，也不因正常 supersede 撤销历史。历史验证不得调用扫描全 Decision 目录的 active_decisions 来决定旧事实；只消费事件明确 pin 的快照。

**最新成功操作重试**：先识别最新已提交事件，按 v5 §8.1 重算固定键和完整输出，重验当前真实 GREEN/闭环/required 集/整个文件/HEAD/工作区；当前明确 Decision 文件字节还须与已记录 accepted 字节一致，变化拒绝重试但不抹掉历史事实。旧 before SHA 与事件旧快照比较，不能与发布后当前 Finding 比较；不再次分配目录候选、不探能力、不更新时间或 append。非最新操作拒绝，不当作首次请求。

接受 Decision 自身不进入预览摘要的循环。accepted 原字节 SHA 只在接受后进入事件与已有固定 retry key。任何 attempt 把未来 Decision SHA 塞回 preview、把发布时间/inode塞入授权或在重试分支重做 absent-directory 前提，都拒绝。

## 6. critical related 审批：只抽取一个既有谓词

当前单/批次继续分别调用 `validate_finding_closure_evidence` / `validate_finding_closure_batch`，当前 HEAD/工作区、实际执行、required 集和错误优先级不变。

拟在 `evidence_validator.py` 内仅抽取私有 `_require_critical_related_approval(finding)`，把现有两个相同审批谓词移动到同一实现；单/批次在原位置调用，保持 `CRITICAL_RELATED_APPROVAL_REQUIRED`、原 Exception 类型及覆盖检查先后顺序。helper 本身不放宽任何证据、HEAD、coverage 或 batch 条件，不增加通用历史模式。

历史 owner 在已逐份校验原始执行和 scope/批次类型后，仅当单引用 scope 为 related 或原批次 related 时调用同一谓词。critical 时仍要求 closure 为 dict、mode=related、critical_related_approved **is True**、source=user、approved_at 为非空白字符串。不得接受真值替代、添加时间新鲜度、重绑新回执摘要、从本轮 grant 推导审批或写入新批准。

混合 origin 的 legacy 批次逐份使用各自 pin 的 HEAD/workspace；不改写成员字段，不给现有批次验证器虚构一个共同 origin，不制造聚合回执。只抽取审批谓词不能被描述为证明了首个 legacy 年代的全覆盖；边界见 §4。事件当轮的新 batch 必须共同匹配本轮目标，其覆盖验证仍直接复用现有 batch API。

## 7. 大小、读取权限与失败

Finding1MiB、单事件4MiB、最多64事件、去重历史载荷32MiB和闭环4/16MiB不变。完整 grant 嵌入 accepted 快照会消耗事件空间，不能以重复信息为由超限、裁剪或只留 hash。事件完整原始字节（包含全部 base64 内容，而不只是摘要/引用）和已确认的各历史 evidence 原始字节计入现有去重历史预算。内嵌 Decision/旧 Finding 的解码缓冲不是另一份磁盘来源，不伪造 inode 或借 evidence 路径向 HistoryBudget 登记；分别在分配前检查解码上限，不将重复解码误计为新的历史执行。当前 Decision 在读入前设置不超过4MiB上限，不改变其他领域的 Decision 读取上限。授权检查时对已知载荷做早期大小拒绝；内部 publication_id/候选 inode 等真实值分配后、事件 payload 固定时再做最终整体4MiB及历史32MiB检查，任何 canonical 发布前必须全部通过。不能为提前计算完整事件而伪造未来 inode；最终超限时仅依 v4 规则保留私有残留、规范位置不变。

只读明确 Decision/index、Finding、事件和 evidence 依赖；上述新字段不授予扫描 Decision/事件/档案树、任意路径或执行旧代码的权限。严格解码仅限维护领域新读入的快照/当前授权；不重构通用 YAML/parser。Context 已有精确读取/冷导入约束不放宽。

拒绝必须有稳定错误类别，但实现计划再确定新维护专用错误码；旧验证器错误和语义保持。不写 source_review、critical批准、task/impact、原始回执或旧事件来“修复”坏输入。

## 8. 拟增加的实现修改面（批准后才登记）

- `src/harness/schemas/decision.schema.json`：新增可选维护字段和封闭 PreviewV1/grant 定义；现有记录/两类 grant 不变。
- `src/harness/proof_history.py`、`tests/test_proof_history.py`：accepted 快照领域验证、完整来源/预览复算、历史审批复用；完成 validate_registered_history 才可完成 P-003。
- `src/harness/evidence_validator.py`、`tests/test_evidence_validator.py`：仅上述私有审批谓词提取及保持行为的反例，不改泛用默认。
- `tests/test_decision.py` / `tests/test_schema_resources.py`：新字段 shape 和旧两类授权/旧 Decision 兼容性；使用既有资源，不新增 schema 依赖或任意动态引用能力。
- 原 P-005 的 `proof_maintenance.py` / `tests/test_proof_maintenance.py`：共享预览编码、当前 selected grant 与重试检查；CLI/controlplane 仅保留原薄路由职责，若需要改通用 propose 需再停审。
- 原 P-006 当前校验/Context 与 P-007 文档/打包责任不变；本补充不是启动 P-004 的命令。

待全文批准后另存修订实施计划并经审查，通过原生接口登记新增修改面/测试/契约影响；保留已完成前缀、原 BEGIN、全部 receipts，不 reset 或手改执行状态。不在本轮执行上述登记。

## 9. 验证与审查要求

后续按明确 selector 串行、原生真实 receipts、python -B、既有外层预算执行，不跑全仓。

1. Schema/领域：旧记录两类 grant 均兼容；维护 payload 未知/缺字段、bool冒充版本、错 operation、非法摘要/换行、混合选项、非空 constraints、错误 source_review 拒绝。未选维护选项不能授权。
2. 完整绑定：PreviewV1 每项逐一改动/删除；即使攻击者重算 preview/event/output SHA，仍因来源事实/selected绑定/链/原始字节不符拒绝；嵌套 prior_events 与注册清单不能遗漏/夹带/重排冒用。
3. 无循环：先预览、后原生 propose/用户选中接受，accepted 字节进入事件/重试键；只改 reason、另一节点/空白、required 集、source SHA 都要求新预览/接受。
4. 历史：临时真实仓库 RED/GREEN/闭环，允许相等/祖先，保留所有原 bytes/inodes；原始缺审批/非法 scope、任务/节点不符拒绝。多轮旧 Decision 当前 supersede 不抹历史；错 accepted 快照、选项、未选 grant、缺注册源拒绝。
5. 审批提取：覆盖 TASK-118 的原 malformed 单引用情况和 batch；major 保持，覆盖不足的错误先于审批错误；历史混合 origin 不伪造统一 HEAD；当前分支旧/失败/过期/无实际执行保持拒绝。
6. 重试：发布后的 before SHA 与当前不同仍可按原键验证；改当前 Decision 字节仅阻止重试，非最新操作拒绝，无 append/候选/探针/更新时间。每一当轮新闭环按该轮绑定 required 集重放，当前还必须匹配实际 impact。
7. 预算/权限：Decision 原始与嵌入事件大小边界、历史32MiB去重/+1，嵌套巨大数组在上限前拒绝；不扫描、不执行旧树、不安装依赖、不产生pyc。

本轮只能做文档自检，不能替代用户/获授权独立审查者对补充全文的审查；不调用 Codex/嵌套审查者。尤其请审查 §4 的 legacy 历史覆盖边界、§6 的最小共享谓词抽取及 §8 新增修改面。批准选型不是批准这些细节。

## 10. 本轮停止点

补充全文尚未批准；不更新实施计划、不改源码/Schema/原生状态/证据关联，不收集伪 RED，不宣称现有242项测试覆盖本补充。旧证明文件原样保留，文档变化是否影响工作区指纹以实际诊断为准，不冒称仍为当前覆盖。

下一步：用户或专门获授权独立审查者审阅本补充，明确批准其摘要（或给出修改意见）。全文批准后才制定并审查实施计划更新。本补充批准也不授权真实 Finding 维护、Gate/DONE、目录运行探针、存储激活/迁移/GC、commit/push/release。
