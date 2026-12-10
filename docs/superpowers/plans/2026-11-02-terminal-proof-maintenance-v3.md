# Terminal Finding Proof Maintenance Implementation Plan v3（待复审）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, after this plan is reviewed. Steps use checkbox (`- [ ]`) syntax for tracking. No Codex or nested reviewer dispatch.

**Goal:** 为同一白名单任务内的 VERIFIED/CLOSED adversarial Finding 提供显式、可审计的跨 HEAD 证明维护，不改变生命周期或当前证明严格性。

**Architecture:** 用独立维护 owner 分离历史来源与当前证明；原 Gate 对带维护字段的 Finding 互斥改走该 owner 的验证入口。事件按明确引用放入 proof-maintenance 命名空间，首次目录必须与 Finding/事件属于同一 owned publication。先做发布协议可表达性检查，无法满足即停止回设计审查。

**Tech Stack:** 现有 Python、Path/hashlib/json、YAML/jsonschema、source_access、Decision、publication/journal/recovery；不加依赖。

**Spec:** 冻结 v5 副本 `docs/superpowers/specs/2026-11-02-terminal-proof-maintenance-design.md`，SHA256 `a7b8cdfd8e227797a541891c77db50eb7a2cdbf148f040c6c336abe63ee9d711`；目录补充设计 v3 `docs/superpowers/specs/2026-11-02-owned-directory-publication-supplement.md`，SHA256 `12e221ddfa5ddbb89090f2b1efd7aec33f2aa9e74fb2cb952fc1fffdcdd0f1e1`。后一对象全文及其 §8 七项细化的批准由审查者依据用户授权按该摘要发出；不表述为用户亲自逐字发出的批准句。正文“尚未批准”保留为冻结原文，不改写摘要。

**Task:** TASK-120，基线 `5c1f80f9a34c80c07a2dcd2763800c908c4fe69d`。已创建、分类 Q3/STRICT，目前保持 SPECIFYING；未开始业务实现或测试。

**Revision basis:** 原计划 `docs/superpowers/plans/2026-11-02-terminal-proof-maintenance.md`，SHA256 `e02fa72891f75b1a647286d1b343e90bf5b9c7c3693ca212d1c706f37e6b3604`，此前已由用户按摘要明确批准。本 v3 基于尚未批准的计划 v2（SHA256 `9e763eb66b882b3ea43484211e176d60147eb5f6257dc1c453b578e5bddc162d`）另存，不改原计划、v2 或获批规格字节；仅补目录 capability 往返探针、forward 私有空 namespace 负例及批准主体表述，原 reason/授权/历史/Context 等要求不删。

**Execution status: PAUSED_PENDING_PLAN_REVIEW.** 本轮仅获准修订计划，不重跑 P-001、不写实现或测试、不创建规范目录。P-001 既有结论仍为 STOP_DESIGN_REVIEW；本 v3 通过重新审阅后，才允许另行获准的 P-001 再评估。补充设计批准不是本计划批准或 CONTINUE，更不是真实维护、Gate/DONE、激活、提交/发布许可。

## Global Constraints

- 仅 IMPLEMENTING / VERIFYING / REVIEWING 任务；仅当前 task_id 下 adversarial、VERIFIED/CLOSED；其他状态、归档/跨任务/诊断类拒绝。
- Finding 1MiB；单事件 4MiB；最多 64 次维护；一次验证去重历史载荷 32MiB。现有闭环单份 4MiB/合计 16MiB、批次 2–64 不变。超限只拒绝。
- 不变：Finding 生命周期、原 verified_at/confirmed_at、RED 引用、测试节点、身份/场景/严重性/修复事实、既有 critical 审批；不自动补批或按新证明重绑审批。
- 回归文件路径取 `regression_test.path.split("::", 1)[0]`，校验仓库边界后读取整个文件原始字节计算 SHA256，不取节点名或函数切片。允许同 HEAD 的非严格祖先关系；历史 RED 不是当前执行证明。来源查询只读 Git，禁止 checkout、fetch 和执行旧树。泛用 validate_evidence 默认 HEAD/新鲜度规则不改。
- 事件仅 `.harness/proof-maintenance/<32hex>.json`；独立 schema；不得进入 evidence JSON 扫描或伪装证据 envelope。
- 首次固定单级目录的 owned mkdir 为同事务私有空候选（`mkdir(mode=0o700)`，权限不放宽）、先 durable 登记身份、再 no-replace 发布同一 inode。目录/事件/Finding 同事务；回滚将确认空目录移回私有区保留，不 unlink/rmdir。禁止事务外规范 mkdir、独立初始化提交或激活 storage 绕行。dry-run 严格零文件写入，含私有准备和写入式 capability 探针。
- 原始回执/已提交事件不可改删；未提交回滚仅撤销身份确认的本事务产物，未知对象保留并明确拒绝。
- 运行只限临时 synthetic 仓库，禁止维护真实 Finding、写 Gate 或 DONE、存储激活/迁移/GC/删除、提交/推送/发布/安装依赖。
- 计划阶段不修改源码或生成虚假 RED。实施前完成原生 Contract、Alignment、精确 scope、Interface Contract、minimal check；不得手改状态/重置执行日志。
- 测试串行、按文件/显式节点有界执行；实际原生回执，不合成 test_execution、不运行整仓测试。元数据单独变化不触发成功测试重跑。

## Review Focus

1. **首次目录不存在/kill 后创建身份不足**：停止或恢复，不能认领同名空目录；P-001/P-004 的可表达性与 kill 测试覆盖。
2. **发布后 Finding 已改变而旧 preview 仍用于重试**：最新 operation 独立重试，不能先跑 before-SHA 检查；P-005 覆盖。
3. **事件独立 schema 出现在 Context**：显式路径追加，不替换既有允许集；误放 evidence 仍报 INVALID；P-006 覆盖。
4. **提交后历史 RED/畸形 maintenance 字段**：替代旧 current-HEAD RED 路径且不能降级；当前 GREEN/闭环严格不变；P-003/P-006 覆盖。
5. **相同 node、整个文件已改变/规范成员换序/历史链断裂**：绑定整文件摘要、集合规范化、不修复旧链、不推导审批；P-002/P-003/P-005 覆盖。

## 文件与接口边界

- `src/harness/proof_history.py`（新）：历史来源、事件链、预算、规范摘要与引用。只返回已验证事实，不拥有状态推进或发布。
- `src/harness/proof_maintenance.py`（新）：一个领域 owner；预览、selected-grant 准入、成功重试、事务组装与当前证明验证。
- `src/harness/schemas/finding-proof-maintenance-event.schema.json`（新）：事件/原始来源的严格版本结构；Finding schema 增加严格 proof_maintenance 子结构。
- `src/harness/{cli,controlplane,quality_gate}.py`：薄路由和互斥验证分流，不复制审批逻辑。
- `src/harness/context/{freshness,source,read_scope}.py`：明确事件依赖、独立 schema 读取、scope 追加、冷导入；`schema_resources.py` 登记资源。
- `src/harness/publication_owned_directory.py`（新）：固定用途的 v4 prepare/publish/replay/recovery，隔离 v2 文件协议；规范目录身份与依赖顺序只在本 owner 表达。
- `src/harness/{transaction,publication_journal,transaction_recovery}.py`：现有 publication owner/锁和精确 v4 恢复分派衔接；旧 v1/v2 文件协议不改，storage v3 不复用。仅 P-001 经新计划复审后再评估放行才可实施 P-004，不静默修改 reader/wire 约定。
- `tests/test_proof_{history,maintenance}.py`（新）及既有 Finding/Gate/Context/publication/打包测试；不重构无关模块。

owner 对外领域接口（计划签名，不是已存在 API）：
- `preview_terminal_proof(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *, reason: str) -> dict`：无写入，返回包含维护原因的规范计划/摘要/operation_id。
- `apply_terminal_proof(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *, reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict`：首次发布或已提交重试，同一发布锁。两个入口必须接收同一维护原因；CLI 显式要求 `--reason`。reason 必须是去空白后非空的字符串，原始字符串原样进入预览/授权/事件，不静默改写。原因通过 preview hash 绑定到设计 §8.1 固定重试键，不擅自改变其字段集合。
- `validate_terminal_proof(root: Path, finding: dict, impact: dict, *, current_head: str, current_workspace: str) -> None`：Gate 共用验证，返回成功或稳定领域错误。
- `maintenance_dependency_paths(root: Path, findings: tuple[dict, ...]) -> tuple[Path, ...]`：仅明确事件引用路径，不扫描目录；坏格式拒绝，内容验证仍在有权限的读取入口完成。

历史模块接口：
- `canonical_closure_members(root: Path, refs: tuple[str, ...], *, kind: str) -> tuple[dict, ...]`：受限快照、重复拒绝后 UTF-8 ref 排序，结果带规范 ref/raw SHA/本次 inode 与原字节。
- `validate_registered_history(root: Path, finding: dict, *, current_head: str) -> dict`：经 schema/授权快照/祖先/历史回执验证的来源事实；不能用于当前 GREEN 的历史放行。

---

### P-001：发布协议可表达性检查与硬停点

**Files:** Read `src/harness/{transaction,publication_journal,publication_fs,transaction_recovery}.py`；检查 `tests/test_publication_journal.py`, `tests/test_transaction_recovery.py`；对照获批目录补充 v3 与本计划 P-004，输出外部可审阅的 capability note，不改产品。
**Interfaces:** 输入原 §8.2 停点和新获批协议约定；输出明确 `CONTINUE` 或 `STOP_DESIGN_REVIEW` 及证据。初次检查结果仍为 STOP；本轮修订不执行复评。

- [ ] 仅在本 v3 计划经重新审阅且获准复评后，逐项映射：候选私有准备、初始 durable 身份/目录 intent、同 inode no-replace 发布、动态父依赖、Finding/事件原子性、intent+progress+位置+namespace、只逆向恢复、reader/旧格式兼容。
- [ ] 明确当前事实：Member 只有 path/expected/payload；v2 的 prepare 用 create=True 提前补规范父目录，却无 owned 目录成员和目录回滚；recover 才是 create=False。新能力需实现获批 v4，不能宣称现有 v2 已支持；storage journal 的 mkdir 不是替代授权。
- [ ] 只读判断获批 v4 方案及 P-004 精确接口是否覆盖原先无法表达的目录生命周期。此处 CONTINUE 只表示设计缺口已由经审协议覆盖、可在原生实施准入后实现，不是代码功能已存在或故障测试已经通过。
- [ ] 仍不创建真实 canonical 目录、不执行真实维护或原子能力探针，不伪造 RED。若必须引入超出获批补充的 wire、reader capability 或恢复约定，继续输出 STOP_DESIGN_REVIEW，列出新缺口，P-002 及以后停止。
- [ ] 只有逐项映射及用户要求的审查边界满足后才可记录复评结果；后续实际实现/测试还需原生 Contract/Alignment/minimal/状态准入。**本计划不预先宣称停点已通过，也不绕过复评。**

### P-002：严格 schema、规范形式与预算

**Files:** Create event schema、`proof_history.py`、`tests/test_proof_history.py`；modify Finding schema、`schema_resources.py`；不动 Gate 宽松路径。
**Interfaces:** 输出 `canonical_closure_members`、严格维护元数据结构；P-003/P-005 消费同一规范列表/摘要规则。

- [ ] 在可执行测试中断言受限事件名、单/批次格式、同文件不同拼写拒绝、UTF-8 顺序稳定、未知版本/字段拒绝。RED 必须是协议断言，不是缺模块/import/收集错误。
- [ ] 固定 canonical JSON 编码与完整字段路径：Finding 的最新事件 SHA 字段投影如何移除、事件输出投影 SHA 如何避免自引用；在两个不同字典插入顺序下验证字节相等，并 pin tamper 反例。
- [ ] 逐项测试 1MiB、4MiB、64、32MiB 的边界与 +1；去重只按已确认的规范身份，不能通过重复路径逃预算或消除重复错误。
- [ ] 实现最小规范读取/预算/schema，保留 batch 的单份4MiB/合计16MiB。新事件绝不产生 evidence envelope。
- [ ] 串行收集本文件与 `tests/test_finding_schema.py`, `tests/test_schema_resources.py` 的真实回执；保存精确 selectors，按原生 Plan 记录实际证明。

### P-003：注册历史来源与不可变链

**Files:** `proof_history.py`, `tests/test_proof_history.py`；复用 `evidence_validator.py`，不改其泛用默认校验。
**Interfaces:** 输出 `validate_registered_history`；注册源只从原 Finding 明确引用提取，不能另选 RED。

- [ ] 用临时仓库真实 RED/GREEN，证明同 HEAD 及提交后历史 RED 以 origin 验证；非祖先、不可解析 HEAD、错误 task/subject/test、before/after 漂移拒绝。同一提交满足非严格祖先。
- [ ] 明确并测试首事件旧 Finding 快照与逐份来源注册、selected 用户授权绑定，记录 legacy 没有密码学来源的信任边界。缺 RED 不补造，固定测试节点。
- [ ] pin 回归路径提取为 `regression_test.path.split("::", 1)[0]`，校验边界/no-follow 后断言整个文件原始字节摘要；带类/参数化等多个 `::` 的节点也只取第一段文件路径。同文件别的测试或空白变化必须进入新预览/授权；重命名节点拒绝。
- [ ] 对 Git 调用加记录探针，来源验证仅允许只读提交解析/祖先查询；任何 checkout、fetch、旧树执行尝试均使测试失败，不通过临时切换工作树完成历史校验。
- [ ] pin GREEN 链输入/输出相邻连接与末项匹配、只增一项、闭环单独变动不造 GREEN 自环；循环/跳号/替换/缺事件/旧回执字节改变拒绝。
- [ ] 明确 historical Decision 当时快照与 apply 当前有效性之别；普通 supersede 不变成撤销，缺 critical 审批不能注册洗白。
- [ ] GREEN 历史跨 HEAD 只在新维护链领域内使用注册来源；旧 FIXED refresh 路径和无维护字段路径不变。

### P-004：固定用途 v4 目录发布与只撤回恢复（仍受 P-001 停点约束）

**Files:** Create `src/harness/publication_owned_directory.py`, `tests/test_proof_maintenance_publication.py`；modify `transaction.py`, `transaction_recovery.py` 的 owner/分派衔接；读复用 `publication_journal.py`, `publication_fs.py`，不将新成员塞进 v2。回归 `tests/test_publication_journal.py`, `tests/test_transaction_recovery.py`, `tests/test_publication_publish.py`。

**Interfaces（计划签名，未实现）：**
- `DirectoryBefore = Literal['absent'] | tuple[int, int]`；元组为已验证 existing 目录的 `(device, inode)`，不接受任意路径。
- `prepare_owned_directory(root: Path, *, maintenance_operation_id: str, directory_before: DirectoryBefore) -> ContextManager[PreparedOwnedDirectory]`：要求持有原 publication 锁且已通过 owner 的首次授权检查；只在 apply 私有区准备候选/能力。handle 暴露只读 `publication_id: str`、`directory_identity: tuple[int, int]`、`mode: Literal['create','existing']`，供 P-005 生成绑定事件；fd/slot 与 mutable 状态保持私有。
- `publish_owned_directory(prepared: PreparedOwnedDirectory, artifacts: tuple[StagedArtifact, ...], *, expected_sources: dict[str, bytes | None], after_publish: Callable[[], None], outcome: PublicationOutcome) -> None`：恰好新事件和选中 Finding 两个文件；完整 initial journal durable 后才发布规范对象，返回通过原 outcome/异常表示 committed 或 partial。
- `recover_owned_directory(root: Path, operation_path: Path) -> None`：连续持锁，只接受精确 v4/kind/purpose；未 durable COMMITTED 时仅结算并逆序撤回，绝不恢复前向发布。
- `check_owned_directory_capabilities(private_capability_fd: int) -> None`：新 v4 owner 内部的目录专用探针，只在授权后的 apply 私有 capability 区运行，验证下述目录 no-replace 往返；不修改或替代全局 `publication_fs.check_capabilities`。

**准备/owner 衔接：** P-005 先完成授权/源检查，再进入 prepare context；候选 inode 分配后，用 handle 的真实 publication_id/directory_identity 生成事件原字节、再生成带该事件摘要的 Finding；两个 payload 固定后交 publish。这样无需在 preview 伪造 inode，也不在事件哈希固定后改 payload。context 未进入 publish 或准备失败时只关闭 fd、保留私有残留；规范位置不变，不自动清扫。锁覆盖完整过程，handle 不得跨锁、跨根或重复调用用于另一操作。

**v4 编码/角色约束：**
- 固定 `version=4`, `kind=publication_owned_directory`, `purpose=finding_proof_maintenance`；manifest/frame 单独严格 parser，未知字段/版本/用途拒绝。不能借改 v2 parser 接受新语义。
- manifest 固定内部 publication_id、用户 maintenance_operation_id、根及私有 storage 身份、规范 existing parents、唯一固定 directory 声明、恰好两个 file members、state/intent；files 仍有 before/after raw SHA、original/candidate inode、slot 和 progress。
- directory 声明按 create/existing 分支严格验证：create 的 before=absent，记录候选 slot/identity 与自身 progress；existing 记录原目录 identity，仅为依赖，无创建/撤回 progress。两种角色不能互换。
- 事件的 parent 引用该固定 directory 对象，不能要求 create 模式的 canonical parent 在 PREPARED 已存在；Finding parent 仍为已存在且固定的父目录。按候选实际位置验证 fd/path，不靠 create=True 补 canonical 父目录。
- immutable projection 移除受限 state/intent/progress 后必须一致；每个成员 intent 记录 forward/abort、预期前后位置/身份，frame 摘要链与合法状态边单独验证。位置不覆盖 durable intent/progress。
- 新维护 preview 包含目录 absent/existing 前提，进入原 preview hash；不改 §8.1 retry_key 字段集合。成功重试依据事件中已提交目录 identity，不能再次要求目录 absent。

- [ ] **TDD：准备和零写入。** 断言 dry-run 不建任何私有/规范/staging/retained/journal 文件，不运行写入式 capability 探针。apply 的候选 mkdir 传 0o700，权限不放宽；existing 目录不 chmod；私有候选 identity 和父目录同步后才能写 initial manifest。初始 manifest 之前 kill 时 canonical 未变，孤立私有残留不被认领/删除。RED 是行为断言而非缺 import。
- [ ] **TDD：固定用途/parent 类型。** 拒绝其他目录、嵌套新目录、额外 file、错误 Finding/事件规范名、目录 symlink/文件/身份替换；create/existing 角色不可重解释。private slot 与 canonical directory 都必须 no-follow、同设备，缺能力/跨设备拒绝，无 copy/delete fallback。
- [ ] **TDD：真实目录 capability 往返。** 现有 `publication_fs.check_capabilities` 只探普通文件，不能当目录证明。新 owner 在已授权 apply 的私有 capability 区准备两个身份已知的空目录 A/B（0o700，不放宽权限）：先验证 A→已占用B 的 no-replace 必须拒绝且两个 inode 不变，再验证 A→空闲C→原名A 的目录往返，每步同步父目录、no-follow 重开核对同一目录 inode，最后 A/B 身份保持且 C absent。探针对象仅留在私有区，不做物理清扫；失败即拒绝，任何 canonical 发布之前结束。不在 dry-run 调用，不改全局 publication_fs 或以文件交换探针替代。
- [ ] **TDD：探针反例。** 让旧普通文件探针成功、目录 no-replace/移回/身份保持分别失败；每例都必须拒绝准备/发布，Finding 与规范事件/目录不变，不能因普通文件交换可用而继续。目录检查不是任意文件系统或掉电安全认证。
- [ ] **TDD：前向次序。** durable initial manifest → directory intent/move/同步/progress → event intent/move/同步/progress → Finding intent/exchange/同步/progress → callback → 对象及父目录同步 → durable COMMITTED → retirement；前向调用仅在持锁原 apply。新目录初始空，progress 决定只允许已声明事件；existing 旧事件不枚举内容/转移或取得额外权限。
- [ ] **TDD：恢复禁止向前。** 在 directory/event/Finding 的 forward intent 前后、callback 前后、所有文件已发布但 COMMITTED 未 durable 时 kill；恢复结算身份后仅 Finding→event→directory 撤回。探针断言恢复 forward move/exchange 与 callback 调用次数为0，不因 VALIDATING 或完整文件布局补提交。
- [ ] **TDD：同位置不同 intent。** 对 `private=候选, canonical=absent` 分别给 durable forward、abort intent：前者为未前向执行，仍须复核私有候选身份和预期空 namespace，禁止补 move；后者为逆向完成，也必须检查私有候选身份和空 namespace。两个分支各插入未登记成员，均应保持阻塞、不删未知对象、不记录 ABORTED；forward 分支不能先结算为未应用再跳过复核。无 intent 也按 PREPARED/APPLIED/RESTORED 校验当前位置；不能把 abort 重解释成 forward。
- [ ] **TDD：逆向/未知对象。** 恢复 Finding 原 inode → event 移回私有保留 → 确认 create 目录同一身份且为空后 no-replace 移回候选 slot，再次确认身份/空 namespace并同步；所有成员终态复核成功才记 ABORTED。移回后、RESTORED/ABORTED 前插入未知成员必须阻塞；同名空未知目录、两边同存/同失、外部替换、冲突均不猜归属、不删对象。existing 目录永无逆向动作。
- [ ] **TDD：终态与失败结果。** durable COMMITTED 仅校验退休，不能 abort；durable ABORTED 仅校验撤回终态/空 namespace后退休，不重做补偿。close/fsync/callback/retirement 失败保留主错误及准确 committed/partial，不因输出失败自动重发。已提交目录在后续维护中仅作为 existing 依赖，后续失败不能撤回它。
- [ ] **真实 kill 矩阵。** 覆盖私有 mkdir/initial journal、directory move/progress、event move、Finding exchange、callback、commit/abort、restored/retirement 各边界，含 rollback move 已发生但记录未 durable 的窗口。异常注入不能代替全部子进程 kill；断言 inode、未知内容、canonical absent/原始 Finding、retained 对象均符合补充设计，不执行物理 GC。
- [ ] **兼容/分派。** `recover_pending_publications` 仅精确路由 v4/kind/purpose 至新 reader，其他未知值拒绝；v1/v2 原回归和 storage v3 特殊拒绝不变；旧 reader 面对 active v4 应阻塞而非误当 v2。不宣称隔离任意不守锁 writer。
- [ ] **P-004 收尾边界。** 每条实际用例及阶段回执在临时仓库，先小范围测耗时后有界串行；不维护真实 Finding。不满足补充协议任何一点就停止回设计审查，不预建规范目录或自动换协议。


### P-005：维护 owner、精确授权与幂等 CLI

**Files:** Create `proof_maintenance.py`, `tests/test_proof_maintenance.py`；modify `cli.py`, `controlplane.py`。
**Interfaces:** 实现文件边界中三条 owner API；复用 P-002/P-003 校验与 P-004 的 prepare/publish handle。首次授权通过后才准备私有候选；用 handle 的 publication_id/directory_identity 固定事件与 Finding payload，再交 publish。CLI 仅解析、调用、渲染稳定结果；dry-run 绝不调用 prepare。

- [ ] 测试仅3任务状态/2Finding状态/category/task_id准入，其他全拒绝；preview 不创建目录/文件/Decision。
- [ ] 验证 `--reason` 和两个 owner reason 参数贯通：缺失、非字符串、空/全空白拒绝；只改原因必须改变 preview hash，原 Decision 不能授权改变后的请求。原始原因字节进事件，不静默裁剪后沿用旧授权。
- [ ] 对首次 apply 的原 Finding SHA、origin、目标 HEAD/workspace、canonical 证明集合、required 集、整个文件 SHA、operation/preview、accepted selected Decision 做单变量错误断言；不能自动接受 Decision。
- [ ] 单独 pin 设计 §8.1 的完整 `key_input` 固定字段：协议版本、operation_id、task_id、Finding id、目标 HEAD、workspace、GREEN规范ref/rawSHA、原证明种类、完整规范闭环列表、Decision id/选项/accepted原始字节SHA、原preview hash、required_tests SHA、整个回归文件SHA。每次只删掉或改变一个字段均应拒绝/改变键；尤其不可漏绑整文件摘要、Decision摘要或preview。只调换输入成员顺序不改变规范键。
- [ ] 明确测试预览在 Decision 接受前即可生成，**不包含未来 accepted Decision 原始字节摘要**；Decision 接受后必须反向精确绑定同一 preview hash。更改 preview 后旧 Decision 拒绝；accepted Decision 原始字节摘要只在接受后进入事件/重试键，不能通过把自身摘要塞回 preview 形成循环。
- [ ] 先写成功后原 operation/preview 重试测试：发布后 Finding 与 before-SHA 已不同、原 absent 目录现为已提交 identity 时仍应返回原结果；不再次检查原缺失目录前提、不分配候选/运行 capability 探针。同集合换序相同；逐字段错误键/非最新操作/Decision字节漂移/输出投影漂移/新鲜度漂移拒绝。
- [ ] 实现“已提交最新操作”与“首次发布”互斥入口；只首次检查 before-SHA/currentaccepted/not-superseded，成功重试核对事件快照与当前新证明。已有但未正确引用事件拒绝/恢复，不覆盖。
- [ ] 原子 owner 输入重查 Finding/impact/Decision/全部收据身份与字节/工作区；不可写审批、task/impact/其他义务，不改 verified_at。
- [ ] 断言重复请求不增事件/时间/GREEN 链；只整组换 closure，格式不迁移；current GREEN 真实同 Finding/test，current closure全成员严格验证。
- [ ] 在临时CLI夹具验证所有成功/错误输出和零写入；不对真实任务 Finding 调用维护。

### P-006：Gate 替代分流与 Context 明确依赖

**Files:** `quality_gate.py`, `context/{freshness,source,read_scope}.py`；test `tests/test_quality_gate.py`, `tests/test_context_integrity.py`, `tests/test_context_read_scope.py`, `tests/test_context_dependency_closure.py`。
**Interfaces:** Gate 调 `validate_terminal_proof`；Context 调 `maintenance_dependency_paths` 并用独立 schema/精确源快照读取。

- [ ] 使用真实跨 HEAD 来源写 meaningful RED：带维护链的终态 Finding 应经领域路径可校验，但旧实现仍尝试 current-HEAD RED 并拒绝；验证无字段旧路径不变，null/畸形字段不得降级。
- [ ] 在旧 RED 调用前互斥分流。增加显式调用计数探针：在真实跨 HEAD 的已维护 Finding 用例中，记录旧 `finding_proof(red, current_head)` 所用 `quality_gate.validate_evidence` 调用（以 RED身份/expected_success=False/current_head 区分），断言**调用次数为0**，不能仅靠最终成功推断分流；即使实现吞掉旧异常，计数仍必须抓到调用。未维护 Finding 对照必须调用旧路径并保留 HEAD 拒绝。若局部函数无法直接 patch，就探测其既有验证 seam，不为测试重构公共 API。
- [ ] 新入口只为注册历史使用来源 HEAD，当前GREEN/闭环仍调用同一原验证器；分别计数确认这些当前检查实际执行。critical审批缺失/错误仍拒绝，不修改批次策略。
- [ ] Context事件只在 proof-maintenance 精确引用中，旧 evidence scan保持。测试误放独立JSON进evidence仍INVALID、STALE旧RED可留存、未引用事件不授予读取权。
- [ ] 冷子进程+热字节码+产品包位于synthetic工作区，真实Context生成/验证；同缓存直接读取和未知控制文件仍拒绝；不替换原允许集，不加目录通配豁免。
- [ ] required_tests追加使旧覆盖不足仍拒绝；其他Plan/REQ/INV/build过期仍能独立阻塞，维护不产出整任务PASS。
- [ ] 修改可信导入闭包时按实际模块审阅其直接I/O边界，不把新owner随意标adapter以绕过扫描。

### P-007：文档、打包与限定交付

**Files:** `skills/reproduce-finding/SKILL.md`, `README.md`, `README.zh-CN.md`（仅说明新增命令及边界）；test `tests/test_readme_docs.py`, `tests/test_package_resources.py`, `tests/test_wheel_isolation.py`, `tests/test_clean_build.py`。
**Interfaces:** 文档引用最终CLI/错误码；独立event schema进入wheel/resources，不把维护事件目录打包为代码或evidence。

- [ ] 文档明确3状态/当前任务/2终态范围、独立事件目录、来源准入非密码学认证、旧字段无迁移、critical审批分离、预算/拒绝/幂等/恢复和非严格祖先。
- [ ] 新资源与owner入wheel；控制数据不入包；用现有支持的离线backend和现有依赖验证，不安装依赖、不发布。
- [ ] 最终源码冻结后才收集受影响文件的完整required集合，先复用仍fresh且同HEAD/命令/环境的实际回执，再补缺失；源变更依法失效，禁止聚合test_execution。
- [ ] 提供独立Reviewer五类失败面与每项实际运行/未运行说明；用户/指定模型/专用Reviewer审阅，不能用本地复杂度检查代替独立审查。
- [ ] **实现阶段交付到可审查状态即停止**：不运行真实Finding维护、不写Gate/DONE、不激活存储。不在本计划执行commit/push/release；后续任何验收命令由另行明确授权的阶段处理。

## 验证调度和停止条件

- 原生collector命令采用绝对 `PYTHONPATH="$PWD/src:$PWD/tests"`、`python -B -m pytest -q -p no:cacheprovider` +显式文件/节点；每条带对应 `--covered-test`。先记录批次，再运行，不拼全仓。
- 新测试与publication kill矩阵耗时未知，使用小节点组实测后确定限时；现有相关文件历史耗时只能作参考，不能当当前证明。外层留回执落盘余量，不擅自提高native预算。
- assertion/setup/collection/timeout/partial任一出现停止调度，保留实际结果后诊断；错误夹具不当产品RED。别重跑整个成功集合。
- canonical目录可表达性不过、授权不精确、source/HEAD/index变化、历史预算超限、未知writer/待恢复记录，均不继续业务维护实现或自动换方案。

## 规格映射与计划审阅状态

- Spec§3–6：P-002/P-003/P-005；§7：P-002/P-003/P-006；§8与§8.1：P-004/P-005；§8.2：P-001硬停点+P-004；§9：P-006；§10：各任务TDD/故障清单+P-007限定验证；§12两决定：全局约束。
- 计划自查：历史/当前证明分离、事件扫描/冷导入、重试/循环摘要、GREEN链、mkdir/recovery、当前审批和新鲜度都明确有任务负责；没有伪造RED、自动Decision或真实维护入口。
- **P-001 状态仍为 STOP_DESIGN_REVIEW**：其已完成的只读检查指出 v2 没有 owned 目录成员，并校正 prepare 实际用 create=True 的事实；不能把恢复 create=False 推断成 prepare 不创建。当前 v2 不能表达已要求的目录生命周期。
- 目录补充设计 v3 的全文及 §8 七项细化，已由审查者根据用户授权按 `12e221dd…0f1e1` 批准；其规则落实于本 v3 的 P-004 和必要 owner/重试衔接。不将批准主体改写为用户亲自发言，本修订计划仍未批准。
- 本 v3 获准后才可另行重新评估 P-001。重新评估须将上述精确新协议与剩余缺口逐项映射，不能声称当前 v2 API 已有这些能力。若需要超出获批补充的新 wire/恢复语义则再次 STOP；不得自行改成 CONTINUE。
- TASK-120 不因修订文档推进；不运行真实 Finding 维护、不写 Gate/DONE、不创建规范目录或激活存储。本轮只另存本 v3；原计划、计划 v2、冻结 v5、获批补充 v3 字节不变，不改 native 状态/Decision，不执行实现/测试。
- 原计划的 reason/固定 key_input 逐字段负例、preview/Decision 无循环绑定、Gate 旧 RED 零调用探针、首个 `::` 文件路径提取、只读 Git、历史链/审批/Context 规则均保留。
