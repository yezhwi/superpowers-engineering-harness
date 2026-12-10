# Terminal Finding Proof Maintenance Implementation Plan v5（修改后待复审、待批准）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, after this plan is reviewed. Steps use checkbox (`- [ ]`) syntax for tracking. No Codex or nested reviewer dispatch.

**Goal:** 为同一白名单任务内的 VERIFIED/CLOSED adversarial Finding 提供显式、可审计的跨 HEAD 证明维护，不改变生命周期或当前证明严格性。

**Architecture:** 用独立维护 owner 分离历史来源与当前证明；原 Gate 对带维护字段的 Finding 互斥改走该 owner 的验证入口。事件按明确引用放入 proof-maintenance 命名空间，首次目录必须与 Finding/事件属于同一 owned publication。先做发布协议可表达性检查，无法满足即停止回设计审查。

**Tech Stack:** 现有 Python、Path/hashlib/json、YAML/jsonschema、source_access、Decision、publication/journal/recovery；不加依赖。

**Spec:** 冻结 v5 副本 `docs/superpowers/specs/2026-11-02-terminal-proof-maintenance-design.md`，SHA256 `a7b8cdfd8e227797a541891c77db50eb7a2cdbf148f040c6c336abe63ee9d711`；目录补充设计 v3 `docs/superpowers/specs/2026-11-02-owned-directory-publication-supplement.md`，SHA256 `12e221ddfa5ddbb89090f2b1efd7aec33f2aa9e74fb2cb952fc1fffdcdd0f1e1`。后一对象全文及其 §8 七项细化的批准由审查者依据用户授权按该摘要发出；不表述为用户亲自逐字发出的批准句。正文“尚未批准”保留为冻结原文，不改写摘要。另落实用户本轮明确批准的授权补充 v4：`docs/superpowers/specs/2026-11-02-terminal-proof-maintenance-authorization-supplement-v4.md`，SHA256 `0febbdf20150906d9947e65ad8469e40854d1f215aaed45a362f008b33f26f89`；批准对象为该全文及摘要，仅进入本计划修订/审查，不是具体维护操作的 grant。该补充的待批准历史文字同样原样保留。

**Task:** TASK-120，基线 `5c1f80f9a34c80c07a2dcd2763800c908c4fe69d`，Q3/STRICT。当前原生状态 IMPLEMENTING；P-001/P-002 COMPLETE、P-003 IN_PROGRESS、P-004–P-007 未开始；plan-execution sequence=17。既有实作/原始 BEGIN/回执保留，本文件不重置这些事实。

**Revision basis:** 另存自文档审查结论为“修改后复审”的计划 v4 `docs/superpowers/plans/2026-11-02-terminal-proof-maintenance-v4.md`，SHA256 `97efeac1e855a1e4bd69a1cf02fb800f3705a0b272d3852395ea4796456c664c`。其基线计划 v3 SHA256 为 `2c2bbbccf23329f64585423fd2da8568d8c5148f18cd5ec777f5a8bedbc6e0bf`。本 v5 只修已完成前缀的可执行歧义、原生 impact 登记接线及首个 legacy 正向用例；保留各旧版本和批准规格全部字节，不将文档复审当计划批准或独立实现审查。P-004 的协议/kill 矩阵及原约束不删。

**Execution status: PAUSED_PENDING_PLAN_REVIEW_AND_SCOPE_ADMISSION.** 本轮只编写/自检本计划，不重跑产品测试、不登记新修改面、不改 native Plan/状态/Decision，不开始新增实现。获批设计不是本计划批准，也不是自动修改 active P-003 surfaces 的原生能力。执行方式继续由同一 executor 在当前会话 inline 完成；独立审查由用户/专门获授权审查者承担，不派 Codex/嵌套 reviewer。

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
- 授权只来自唯一 selected option 的 `proof_maintenance_authorization={version:1,operation:MAINTAIN_TERMINAL_PROOF,preview:PreviewV1,preview_sha256}`；完整字段/约束直接按获批补充 v4 §2–3，不能用本计划的摘要性描述删减其封闭键。
- PreviewV1 必含 `directory_before={state:absent}` 或 `{state:existing,device,inode}`；现有目录真实身份参与授权，未来候选 inode/publication_id 不参与。首次 apply、历史重放、成功重试三种目录检查严格分开。
- 当前/历史均拒绝重复 option id、悬挂 recommendation.option、悬挂 selected.option、非空 constraints、错误 selected.source；选中即推荐必须 accepted_recommendation，否则 user_override。Schema 在任一选项上互斥维护与另外任一旧 grant；无维护字段的旧两类组合保持兼容。
- 首个注册前 legacy 不重建缺失的当年 impact；逐份原始执行、scope/type/既有 critical 审批仍须合法。每个已维护轮次新闭环复算其授权 required 集；当前/Gate/最新入口仍检查实际当前 impact，三层不得混淆。
- critical 审批只抽同一私有谓词；非 critical 不读 closure，原单/批次位置、覆盖错误优先级、EvidenceValidationError 与 CRITICAL_RELATED_APPROVAL_REQUIRED 均保持，不增加 historical=True。
- 原242项通过属于历史回执，文档/后续 source 变化已使其指纹陈旧，不是当前证明；14项旧 REQ/INV stale 关联仍保留且阻塞，不通过追加/删除/重绑清理。

## Review Focus

1. **首次目录不存在/kill 后创建身份不足**：停止或恢复，不能认领同名空目录；P-001/P-004 的可表达性与 kill 测试覆盖。
2. **发布后 Finding 已改变而旧 preview 仍用于重试**：最新 operation 独立重试，不能先跑 before-SHA 检查；P-005 覆盖。
3. **事件独立 schema 出现在 Context**：显式路径追加，不替换既有允许集；误放 evidence 仍报 INVALID；P-006 覆盖。
4. **提交后历史 RED/畸形 maintenance 字段**：替代旧 current-HEAD RED 路径且不能降级；当前 GREEN/闭环严格不变；P-003/P-006 覆盖。
5. **授权消费表面合法但悬挂推荐/重复 id/混合 grant/目录漂移**：当前与历史两入口同一严格规则，摘要重算不能替代事实；P-003/P-005/P-006 的反例覆盖。整文件变化、换序、GREEN 链断裂仍由原 P-002/P-003/P-005 清单负责。

## 文件与接口边界

- `src/harness/proof_history.py`（本任务已创建）：历史来源、事件链、预算、规范摘要与引用；增补共享维护 grant 消费及历史预览事实重建。只返回已验证事实，不拥有状态推进或发布，也不反向导入 proof_maintenance。
- `src/harness/schemas/decision.schema.json`（新增修改面）：新增维护 grant/PreviewV1/directory_before 封闭定义及每选项维护互斥；无维护字段的旧两类授权原组合不变。沿用既有资源注册，不另建通用 schema 引用解析器。
- `src/harness/evidence_validator.py`（新增修改面）：仅抽取私有 `_require_critical_related_approval(finding: dict) -> None`，现有两个调用点/错误先后顺序与默认校验不变。
- `tests/test_decision.py`、`tests/test_evidence_validator.py`（新增修改/required-test 面）：授权 Schema 兼容性和谓词提取保行为；历史/当前集成反例仍分别由 test_proof_history/test_proof_maintenance 拥有。
- `src/harness/proof_maintenance.py`（新）：一个领域 owner；预览、selected-grant 准入、成功重试、事务组装与当前证明验证。
- `src/harness/schemas/finding-proof-maintenance-event.schema.json`（新）：事件/原始来源的严格版本结构；Finding schema 增加严格 proof_maintenance 子结构。
- `src/harness/{cli,controlplane,quality_gate}.py`：薄路由和互斥验证分流，不复制审批逻辑。
- `src/harness/context/{freshness,source,read_scope}.py`：明确事件依赖、独立 schema 读取、scope 追加、冷导入；`schema_resources.py` 登记资源。
- `src/harness/publication_owned_directory.py`（新）：固定用途的 v4 prepare/publish/replay/recovery，隔离 v2 文件协议；规范目录身份与依赖顺序只在本 owner 表达。
- `src/harness/{transaction,transaction_recovery}.py`：现有 publication owner/锁和精确 v4 恢复分派衔接；publication_journal.py/publication_fs.py 只读复用，不增修改面；旧 v1/v2 文件协议不改，storage v3 不复用。沿用 P-001 已完成设计检查，P-003 完整完成且后续原生准入成立后才实施 P-004；不因本计划重置 P-001，不静默修改 reader/wire 约定。
- `tests/test_proof_{history,maintenance}.py`（新）及既有 Finding/Gate/Context/publication/打包测试；不重构无关模块。

owner 对外领域接口（计划签名，不是已存在 API）：
- `preview_terminal_proof(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *, reason: str) -> dict`：无写入，返回包含维护原因的规范计划/摘要/operation_id。
- `apply_terminal_proof(root: Path, fid: str, green_ref: str, closure_refs: tuple[str, ...], *, reason: str, operation_id: str, plan_hash: str, decision_id: str) -> dict`：首次发布或已提交重试，同一发布锁。两个入口必须接收同一维护原因；CLI 显式要求 `--reason`。reason 必须是去空白后非空的字符串，原始字符串原样进入预览/授权/事件，不静默改写。原因通过 preview hash 绑定到设计 §8.1 固定重试键，不擅自改变其字段集合。
- `validate_terminal_proof(root: Path, finding: dict, impact: dict, *, current_head: str, current_workspace: str) -> None`：Gate 共用验证，返回成功或稳定领域错误。
- `maintenance_dependency_paths(root: Path, findings: tuple[dict, ...]) -> tuple[Path, ...]`：仅明确事件引用路径，不扫描目录；坏格式拒绝，内容验证仍在有权限的读取入口完成。

历史模块接口：
- `canonical_closure_members(root: Path, refs: tuple[str, ...], *, kind: str) -> tuple[dict, ...]`：已实现的受限快照、重复拒绝后 UTF-8 ref 排序，结果带规范 ref/raw SHA/本次 inode 与原字节；不是授权。
- `_selected_maintenance_grant(record: dict, *, task_id: str, decision_id: str, option_id: str | None = None) -> dict`：拟增的共享私有纯消费函数，执行获批补充 v4 §2 的完整 Schema、唯一/成员/constraints/source/accepted 快照规则及 preview 摘要自洽；返回该唯一选中 grant，不证明它等于外部事实、当前索引有效或准许发布。历史传入 event.option，当前 owner 不可另选 option；二者必须复用同一规则。
- `_maintenance_preview_sha256(preview: dict) -> str`：拟增的私有纯规范摘要函数，严格验证补充 §3 完整封闭对象；不是当前事实重读器。由历史复算和当前预览共用，preview 不含未来 Decision 摘要。
- `validate_registered_history(root: Path, finding: dict, *, current_head: str) -> dict`：完成后返回 origin_finding、before_findings、events、grants，以及仅已验证规范 evidence/event 路径的 sources/identities 供 owner 最终源重查；不输出合成执行对象、不认证当前有效性。内部复用已实现 replay_finding_history、historical_receipt、origin_commit 和预算；返回前再次检查所有已读取源。

## 实施前增量准入（不新增 native P-id，不在本轮执行）

- [ ] 先审查/批准本 v5 计划，再只读比对 native Contract/Alignment/INT-015/impact/Plan 与上述新增四个源/测试文件；原20项 required_tests 全保留，增加 `tests/test_decision.py`、`tests/test_evidence_validator.py` 后为22项，不缩范围。
- [ ] **原生 impact 登记与 active Plan surface 登记是两个独立条件。** 下列为以后获准登记时使用的确切命令，本轮不执行；当前 SCOPE_ADMISSION_REQUIRED 尚未解除，不能先运行命令冒充整体准入。获得合法登记路径及相应许可后，用 add-change 登记两个源码修改面；add-test 只登记 required 集合及审计、不补测试文件 changed/owned_paths，因此拟修改的两个测试文件也各需 add-change：

```bash
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-change src/harness/schemas/decision.schema.json
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-change src/harness/evidence_validator.py
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-change tests/test_decision.py
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-change tests/test_evidence_validator.py
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-test tests/test_decision.py
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli impact add-test tests/test_evidence_validator.py
```

- [ ] 登记时逐条核对原生退出码、持久化 changed/owned_paths、20→22 required 集及 ADD 审计；任一命令被拒绝就停止，保留错误和已成功的原生记录，不手改 impact.yaml/current-task scope、绕过审计或重复整组盲跑。若超时先只读确认已落盘项和 pending，再决定是否只补缺失；不宣称14项旧关联一定会或一定不会阻止这些命令。上述命令成功也不能补 active P-003 surfaces，下面停点仍独立成立。
- [ ] 审查新增 Decision wire 对 INT-015/类型化契约的影响；按既有原生接口声明精确兼容性/消费者，不能把外部授权 Schema 标 internal 以逃避审查。不自动接受 Decision 或修改历史批准。
- [ ] 原生 P-003 当前 surfaces 只有 proof_history.py；本修订所需 decision.schema.json/evidence_validator.py 必须有合法精确归属。已核对 semantic_plan_fingerprint 包含每个 item 的 surfaces；现 sequence=17，sync-fingerprint 仅允许空执行历史，按源码会拒绝为 PLAN_EXECUTION_NOT_EMPTY（本轮未运行该命令）。现有 CLI 无 active-item surface 追加接口，当前阻塞未解决；不得把上述 impact 命令当成 Plan surface 登记。任何后续获准路径均须保存已完成前缀及原 BEGIN/sequence，不把新文件藏入未开始的 P-005 来提前改动。
- [ ] 若受支持接口无法在不重置/伪造处置/改原日志的条件下增加 active P-003 修改面，停在检查点 SCOPE_ADMISSION_REQUIRED（计划停点标签，不是新增 native 状态或已实现错误码），报告具体对象/字段及所需另行授权；不能据本计划私改 plan.yaml/fingerprint、借旧任务一次性 Decision 或为此扩通用 Plan/metadata API。本计划不授予这种维护权限。
- [ ] 只有合法登记、冻结/对齐、minimal 与原生准入均确认后才继续 P-003。14项旧 stale 关联与后续最终证明维护授权另行处理；不把 admission ready、Context 全真当 Gate PASS。

---

### P-001：已完成的发布设计约束（仅参考，不是待执行任务）

**原生 COMPLETE，禁止重新 BEGIN、重做复评或重置前缀。** 已有只读映射和 CONTINUE 仅说明获批 v4 设计覆盖目录生命周期缺口，不说明运行时代码或 kill 测试已存在。以下为 P-004 的保留约束，不是本轮勾选步骤：
- 既有 v2 Member 只有 path/expected/payload；prepare 的 create=True 会补规范父目录，但没有 owned 目录成员/回滚；recover 的 create=False 不证明 prepare 不创建。storage 的 mkdir 不是本用途授权。
- 获批映射覆盖私有候选、durable 身份/intent、同 inode no-replace、父依赖、目录→事件→Finding、intent/progress/位置/namespace、逆向恢复及旧 reader 兼容；实际能力和故障验证归 P-004，不重跑 unchanged 的原设计检查。
- 任何超出获批 wire/reader/recovery 的新需要仍须 STOP_DESIGN_REVIEW，不反写已完成状态。真实 canonical/维护/探针仍不在当前文档阶段运行。
- 后续源稳定时如需更新陈旧 proof，仅经合法 native refresh-proof 和真实 manual evidence；这不是重新 BEGIN、重做 P-001 或宣称运行能力已通过。

### P-002：已完成的 schema/规范/预算约束（仅参考，不是待执行任务）

**原生 COMPLETE，禁止重新 BEGIN 或照旧步骤重写已完成组件。** 既有 Finding/event schema、schema_resources 登记、proof_history 基础和 canonical_closure_members 保留；本节不再列可执行 checkbox：
- 受限事件命名、single/batch 互斥、规范/物理重复拒绝、UTF-8 排序和未知版本/字段拒绝继续成立；事件不是 evidence envelope，不放宽 Gate。
- 规范 JSON 与 Finding 输出投影只移除最新事件 SHA，保留更早事实，禁止循环摘要；不同键插入顺序仍产生相同规范字节。
- Finding1MiB、event4MiB、64事件、去重历史32MiB及 batch4/16MiB不变；边界/+1、别名与预算拒绝仍是后续相关回归约束，不能靠重复路径逃限。
- 新 Decision grant Schema 属 P-003 增量，不改事件或固定 key_input 字段来绕过设计。源码变化后的合法证明刷新/相关回归归 P-003/P-007，不是重做 P-002，也不把旧回执当当前证明。

**执行入口：** 本计划批准且全部原生准入条件成立后，第一项新增实现只能从 P-003A 开始；P-001/P-002 的以上普通列表不得当作待执行任务。

### P-003：结构化授权、共享审批谓词与完整历史验证（当前未完成）

**Files:** Modify `src/harness/proof_history.py`, `src/harness/schemas/decision.schema.json`, `src/harness/evidence_validator.py`；test `tests/test_proof_history.py`, `tests/test_decision.py`, `tests/test_evidence_validator.py`，兼容性 test_finding_schema/test_schema_resources。除准入列出的精确增量，不改 decision.py、通用 CLI/Plan API、事件 Schema 或旧 finding_refresh。
**Interfaces:** 产生上文两个私有纯函数、共享 `_require_critical_related_approval` 和公开 `validate_registered_history`；注册源只从原 Finding 明确引用提取，不能另选 RED。root 仍为 `.harness`，不引入另一种根/path 约定。

**已有组件事实：** canonical/预算、整文件快照、只读 ancestry、单份 historical_receipt、结构 event_chain、GREEN 转移、before-Finding 语义 replay 已有实现；完整授权/注册尚未完成。旧成功回执不当成本次增量的测试证据。

#### P-003A：封闭 Schema 与共用授权消费（先做独立可验证增量）

- [ ] 在 tests/test_decision.py 增 `test_maintenance_grant_schema_accepts_complete_preview`：本地 maintenance_decision fixture 提供完全符合补充 v4 §2–3 的完整记录（不是只含 grant 的片段），断言如下。旧 Schema 拒绝合法新字段应表现为真实断言 RED，不是 missing import、collection 或 SetupError。

```python
def test_maintenance_grant_schema_accepts_complete_preview(maintenance_decision):
    from jsonschema import Draft7Validator
    from harness.schema_resources import read_schema

    assert Draft7Validator(read_schema("decision.schema.json")).is_valid(maintenance_decision)
```

- [ ] 增 `test_maintenance_grant_schema_rejects_mixed_option`，参数含 selected/unselected 两种位置及另外两类 grant：Schema 层均拒绝；另断言无维护字段的两类旧 grant 及原组合仍可接受，不新增旧两类的互斥。
- [ ] 在 decision.schema.json 增封闭 definitions：proofMaintenanceAuthorization、proofMaintenancePreview、proofMaintenanceDirectoryBefore，按获批表完整实现各描述/注册成员类型与无未知字段规则。directory_before 为 absent/existing 两分支，existing 的 device/inode 严格整数且下界正确；不能用 bool 冒充版本或身份。只在 options 项添加维护字段与条件互斥，保留旧 definitions 行为。
- [ ] 增 `test_selected_maintenance_grant_rejects_invalid_selection` 参数：重复 option id、悬挂 recommendation.option、悬挂 selected.option、非空 constraints、混合选项、错误 decided_by/source/accepted 状态、错 task/id/事件 option。悬挂推荐反例必须同时具备真实维护选中项和 source=user_override，不能只测推荐即选中的常见路径。
- [ ] 实现 `_selected_maintenance_grant` 与 `_maintenance_preview_sha256`；Schema 之外显式保留原生 `_validate` 的 option id 唯一、recommendation/selected 成员语义；选中即推荐只能 accepted_recommendation，否则只能 user_override。只消费唯一选中项且 constraints=[]；同时执行 Schema 维护互斥，不从文字或其他领域 grant 推导权力。
- [ ] 拟定稳定新领域码：坏载体/选择/封闭结构为 PROOF_MAINTENANCE_GRANT_INVALID，grant 与重建事实/预览不匹配为 PROOF_MAINTENANCE_PREVIEW_MISMATCH；用 ProofHistoryError，不回显 raw 文本或通过 cause 泄露载荷。后续原审批异常不包进这些码。原本已有的 source/history/budget 错误继续复用，不泛化替换。
- [ ] 序列化/摘要只复用 canonical_json；所有 PreviewV1 字段逐项删除/更改反例，尤其目录前提、required 数组/摘要、原始 reason、完整回归文件 SHA、previous SHA、prior_events/注册清单，重算攻击者自己的 hash 仍不能绕过后续事实比对。不增加固定 key_input 或 event 字段。
- [ ] 用原生 evidence run 分别收集完整 tests/test_decision.py 与当前已完成边界内的 tests/test_proof_history.py；缺接口只能先诊断，不冒称产品 RED。新增未实现功能测试须在该行为准备好时纳入文件全集，不靠 skip/xfail 隐藏；本轮计划不实际执行。

#### P-003B：纯审批谓词提取（保行为重构，不制造缺陷 RED）

- [ ] 在 tests/test_evidence_validator.py 先加并运行保行为探针：`test_critical_policy_major_never_reads_closure`、`test_closure_policy_coverage_error_precedes_approval`、`test_single_closure_nonrelated_branch_never_calls_approval`；在原实现上能通过的基线原样保留，不把绿色重构基线包装为产品 RED。非 related 控制流若需隔离 validate_evidence，应明确仅为分支探针；现有 full scope Schema 拒绝回归必须继续通过，不能称 full 输入合法。
- [ ] 抽私有 `_require_critical_related_approval(finding: dict) -> None`：非 critical 在任何 closure 读取前返回。critical 严格 dict/mode=related/flag is True/source=user/approved_at 非空白字符串；失败原 EvidenceValidationError/CRITICAL_RELATED_APPROVAL_REQUIRED。
- [ ] 单引用原验证 → scope 缺失 → 非 related 提前返回 → coverage → helper；批次原形状 → scope/type/逐份执行 → 并集 coverage → helper。只替换原两个审批块；覆盖不足仍先报 RELATED_TEST_COVERAGE_MISSING。无 historical=True、时间 recency、审批重绑或泛用 HEAD 放宽。
- [ ] 完整运行 tests/test_evidence_validator.py，含原 TASK-118 malformed 反例；加函数 seam 调用/读取探针确认上述顺序与非 critical 零 closure 读取，不能只靠最终 PASS 推断。此提取不修改既有单份历史 receipt 的错误桥接；新历史审批调用保持原异常/错误码向外传播。

#### P-003C：完整历史注册与 accepted 快照重放

- [ ] 在 synthetic fixture 用真实 RED/GREEN/闭环 receipts 和原生 propose/accept 生成选中授权快照；事件形状可作为未发布测试输入，明确不是 v4 publication 证明或真实用户维护授权。保留原 b"{}" shape-only 测试的含义，不将旧夹具追认成合法 grant。
- [ ] 增 `test_registered_history_rejects_dangling_recommendation_override`：accepted 快照推荐 id 不存在、真实选中维护项且 user_override，必须拒绝。并测试重复 id、未选 grant、维护混合、非空 constraints、错 source 配对；历史和当前使用同一私有消费规则。错 task/Finding/preview/Decision raw SHA/option 不得仅因哈希自洽放行。
- [ ] 逐项核对首事件 before raw SHA、origin、不变投影、原始审批值及完整注册清单：恰含原 RED、全部 GREEN 链节点、首个旧 closure。规范 ref 排序/按已确认身份去重，无遗漏/夹带/另一 RED；同角色重复输入和物理别名仍拒绝，不可先 set 去重来洗掉输入错误。
- [ ] 实现 validate_registered_history，组合已实现语义 replay 和各份 pin 的执行事实；每份 schema/raw SHA/subject/test/task/before==after/实际结果、可解析同仓 ancestor/equal 必须真实校验。整文件路径仍取第一个 ::；不 fetch/checkout/执行旧树，不读保护的 archive/retained/SDD 来源来补 provenance。
- [ ] 解码 accepted Decision 只在维护领域执行严格 UTF-8/无重复键/有限类型和解码大小约束；先按 §2 全消费规则验证，重算 grant.preview SHA 与 event.key_input.preview_sha256，逐字段比对 before-Finding、events、registration 和真实 receipts。required 数组及文件 SHA 还要与该轮 key_input 一致；previous_regression_file_sha256 首次 null，后续精确接前轮 grant。旧 Decision 当前 supersede 不影响其当时 accepted 快照。
- [ ] Legacy 仅首个注册前不复原缺失旧 impact，仍验执行、scope/type 和 before-Finding 原审批。批次先2–64/related/允许的 unit_test/integration_test/contract_test，再逐份用各自 origin，不伪造共同 HEAD；单回执缺 scope 拒绝。只对 related 调共享审批谓词，并原样暴露 CRITICAL_RELATED_APPROVAL_REQUIRED。
- [ ] 增正向用例 `test_first_legacy_closure_does_not_require_current_coverage`（single/batch，含已有有效 critical 审批）：没有可信历史 impact 快照，原旧闭环真实执行成功、scope/type/原审批均合法，其 covered_tests 严格小于当前 impact.required_tests，历史注册仍须通过；不得把首个旧闭环送入当前 required 集或本轮 grant 集的覆盖检查。同一用例中，该轮 NEW closure 必须实际覆盖该轮 grant.required_tests；配对一个 NEW 覆盖不足的反例仍报 RELATED_TEST_COVERAGE_MISSING。断言读取验证不写 Finding/回执/impact，不生成历史 impact 或给注册清单添加编造的 required 集。此正向边界不是后续轮次免验。
- [ ] 每一已维护轮次 NEW closure 用其 grant.required_tests 通过原单/批次验证器，所有成员共同匹配该轮目标；再允许上一轮 NEW 成为下一轮 OLD。不得把首个 legacy 免重建当年 required 的边界延伸到后续 old_closure。若要求补证首个当年的全集，按规格停止另审，不编造 impact。
- [ ] 增 `test_registered_history_directory_premise_after_commit`：已成功 absent 的事件在当前已有目录时历史重放不再要求 absent、不倒推过去缺失；existing 前提与该事件 directory_identity 不符拒绝。此处只校验 accepted 前提和提交身份关联，不分配候选/扫描目录或声称独立重测过往 absent。
- [ ] 延续既有同 HEAD/提交后真实历史、不可解析/非祖先/任务节点错误、整文件其他节点/空白变化、精确 GREEN 单步/closure-only 无环、历史断链及事件 bytes/inode 竞态反例；返回前对全部明确源重查，不只 event_chain 返回时检查一次。sources/identities 不能含未授权路径。
- [ ] 全历史按1MiB/4MiB/64/32MiB及原批次4/16MiB拒绝超限；事件完整 base64 已计 raw 预算，解码缓冲不伪造磁盘 source/inode；历史源码声明来自 accepted snapshot 而非执行旧树。单份/总量与 +1、无目录枚举的反例必须有实际断言。
- [ ] 串行收集完整 tests/test_proof_history.py、tests/test_decision.py、tests/test_evidence_validator.py，再运行 Finding/schema-resource 兼容对；有当前真实证明且完整满足授权/历史要求，才通过原生规则处理 REQ003/INV003 与 P-003，不能因绑定文件全绿提前完成。旧14关联不自动处理。

**阶段后置边界：** 当前 apply 的真实入口反例由 P-005 完成，Gate 的独立历史重放与当前 impact 对照由 P-006 完成；本阶段纯历史验证不得宣称它们已通过。P-003 完成之前不开始 P-004，计划/原生 scope 没准入之前连 P-003A 也不执行。

### P-004：固定用途 v4 目录发布与只撤回恢复（仍受 P-001 停点约束）

**Files:** Create `src/harness/publication_owned_directory.py`, `tests/test_proof_maintenance_publication.py`；modify `transaction.py`, `transaction_recovery.py` 的 owner/分派衔接；读复用 `publication_journal.py`, `publication_fs.py`，不将新成员塞进 v2。回归 `tests/test_publication_journal.py`, `tests/test_transaction_recovery.py`, `tests/test_publication_publish.py`。

**Interfaces（计划签名，未实现）：**
- `DirectoryBefore = Literal['absent'] | tuple[int, int]`；元组为已验证 existing 目录的 `(device, inode)`，不接受任意路径。该既有内部接口不改：P-005 先严格验证 PreviewV1.directory_before 的 wire 联合，再将 `{state:absent}` 精确转成 'absent'，existing 精确转成 `(device,inode)`；不得把候选身份塞回 wire 或新增路径参数。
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
**Interfaces:** 实现文件边界中 preview/apply/validate owner API；消费 P-003 的共享私有 grant/预览摘要函数与完整历史结果、P-004 的 prepare/publish handle。当前 owner 负责当前事实和明确 Decision/index 快照，不把纯历史验证变成当前 proof 豁免。首次授权通过后才准备私有候选；用真实 handle 身份固定事件/Finding，再交 publish。CLI 薄路由；dry-run 绝不调用 prepare。

- [ ] 增 `test_preview_binds_complete_structured_grant_inputs`：返回完整获批 PreviewV1 及其 SHA/operation；每一表中键均存在且精确等于真实快照/目标事实，尤其 directory_before、注册清单、prior_events、required 数组与 SHA、原始 reason、前后整文件 SHA 与 source_review。不能只返回零散 ref/hash，不能含未来 Decision SHA/候选 inode/publication_id。
- [ ] 增 `test_apply_rejects_dangling_recommendation_override`：真实维护项被选中、source=user_override 但 recommendation id 不存在时拒绝。当前入口显式执行 option id 唯一、recommendation/selected 均在集合、constraints=[]、Schema 任一维护选项互斥、准确 source 配对、当前 ACCEPTED/user/同task/未supersede；与历史共用 P-003 私有消费规则，不能只读 selected 字符串。
- [ ] 在 synthetic repo 通过原生 propose --file/用户选择接受规范载体；当前明确 Decision 及 index 都读 no-follow 快照，核对索引/raw SHA/解析字节一致、task/state/supersession 一致；不为授权扫描无关目录、不自动提议/接受、不能在真实 TASK-120 接受维护 grant。
- [ ] 增 `test_apply_rejects_directory_premise_change`，接受后 absent→existing、existing→absent、device 或 inode 替换分别拒绝并要求重新预览/接受。只改前提必须改变 preview SHA，固定 key_input 字段不增；新稳定码 PROOF_DIRECTORY_PRECONDITION_CHANGED 不取代原 publication/source 错误。
- [ ] 增 `test_apply_directory_callback_uses_registered_identity`：持同一发布锁，候选分配前/规范发布前验原 directory_before；本事务发布目录后 callback 验登记/事件 directory_identity 与 v4 namespace，不能拿自己的新目录去失败 old-absent。existing 模式始终原identity；其它全部源在发布前/回调仍重读。
- [ ] 验证 shared PreviewV1 原因/完整集合/required/整文件/来源事实与当前输入逐项相等，再允许 prepare。当前 Decision ≤4MiB 预读上限；known payload 早拒绝，真实 publication/候选身份分配后最终事件≤4MiB及历史≤32MiB，超限不触 canonical，按 v4 保留私有残留，不伪造未来身份提前计算事件。
- [ ] 增 `test_retry_checks_committed_directory_identity_not_before`：最新已提交原操作重试不再要求 absent 或旧 existing 前提，只核当前目录等于事件 directory_identity；替换身份、Decision raw 字节变化、输出/工作区/required/整文件漂移均拒绝。不得再次 prepare/探针/append/更新时间，不抹掉旧 accepted 历史事实。
- [ ] 完整收集 tests/test_proof_maintenance.py 的真实当前入口反例及 CLI 集成；接口未创建时不得执行整份 blueprint 后把缺 API/setup 当产品 RED。
- [ ] 测试仅3任务状态/2Finding状态/category/task_id准入，其他全拒绝；preview 不创建目录/文件/Decision。
- [ ] 验证 `--reason` 和两个 owner reason 参数贯通：缺失、非字符串、空/全空白拒绝；只改原因必须改变 preview hash，原 Decision 不能授权改变后的请求。原始原因字节进事件，不静默裁剪后沿用旧授权。
- [ ] 对首次 apply 的原 Finding SHA、origin、目标 HEAD/workspace、canonical 证明集合、required 集、整个文件 SHA、operation/preview、accepted selected Decision 做单变量错误断言；不能自动接受 Decision。
- [ ] 单独 pin 设计 §8.1 的完整 `key_input` 固定字段：协议版本、operation_id、task_id、Finding id、目标 HEAD、workspace、GREEN规范ref/rawSHA、原证明种类、完整规范闭环列表、Decision id/选项/accepted原始字节SHA、原preview hash、required_tests SHA、整个回归文件SHA。每次只删掉或改变一个字段均应拒绝/改变键；尤其不可漏绑整文件摘要、Decision摘要或preview。只调换输入成员顺序不改变规范键。
- [ ] 明确测试预览在 Decision 接受前即可生成，**不包含未来 accepted Decision 原始字节摘要**；Decision 接受后必须反向精确绑定同一 preview hash。更改 preview 后旧 Decision 拒绝；accepted Decision 原始字节摘要只在接受后进入事件/重试键，不能通过把自身摘要塞回 preview 形成循环。
- [ ] 先写成功后原 operation/preview 重试测试：发布后 Finding 与 before-SHA 已不同、原 absent 目录现为已提交 identity 时仍应返回原结果；不再次检查原缺失目录前提、不分配候选/运行 capability 探针。同集合换序相同；逐字段错误键/非最新操作/Decision字节漂移/输出投影漂移/新鲜度漂移拒绝。
- [ ] 实现“已提交最新操作”与“首次发布”互斥入口；只首次检查 before-SHA/currentaccepted/not-superseded，成功重试核对事件快照与当前新证明。已有但未正确引用事件拒绝/恢复，不覆盖。
- [ ] 原子 owner 输入重查 Finding/impact/Decision/全部收据身份与字节/工作区；不可写审批、task/impact/其他义务，不改 verified_at。
- [ ] 断言重复请求不增事件/时间/GREEN 链；只整组换 closure，格式不迁移；current GREEN 真实同 Finding/test，current closure全成员严格验证。
- [ ] 在临时CLI夹具验证所有成功/错误输出和零写入；尤其共享审批 EvidenceValidationError 保持原码的稳定 CLI 失败，不漏成 traceback、也不改成维护授权错误。不对真实任务 Finding 调用维护。

### P-006：Gate 替代分流与 Context 明确依赖

**Files:** `quality_gate.py`, `context/{freshness,source,read_scope}.py`；test `tests/test_quality_gate.py`, `tests/test_context_integrity.py`, `tests/test_context_read_scope.py`, `tests/test_context_dependency_closure.py`。
**Interfaces:** Gate 调 `validate_terminal_proof`；Context 调 `maintenance_dependency_paths` 并用独立 schema/精确源快照读取。

- [ ] 使用真实跨 HEAD 来源写 meaningful RED：带维护链的终态 Finding 应经领域路径可校验，但旧实现仍尝试 current-HEAD RED 并拒绝；验证无字段旧路径不变，null/畸形字段不得降级。
- [ ] 在旧 RED 调用前互斥分流。增加显式调用计数探针：在真实跨 HEAD 的已维护 Finding 用例中，记录旧 `finding_proof(red, current_head)` 所用 `quality_gate.validate_evidence` 调用（以 RED身份/expected_success=False/current_head 区分），断言**调用次数为0**，不能仅靠最终成功推断分流；即使实现吞掉旧异常，计数仍必须抓到调用。未维护 Finding 对照必须调用旧路径并保留 HEAD 拒绝。若局部函数无法直接 patch，就探测其既有验证 seam，不为测试重构公共 API。
- [ ] 新入口只为注册历史使用来源 HEAD，当前GREEN/闭环仍调用同一原验证器；分别计数确认这些当前检查实际执行。critical审批缺失/错误仍拒绝，不修改批次策略。
- [ ] 增 `test_gate_history_replay_does_not_recheck_absent_directory`：首次 absent 已成功发布、现在目录存在后，Gate 的历史重放不得再要求 absent，也不得从现目录反推过去缺失；不是仅测 apply 重试。另以 existing 前提 device/inode 与该事件 directory_identity 不符，断言明确拒绝。
- [ ] 增 `test_gate_current_impact_cannot_be_replaced_by_latest_grant`：旧轮次按其 grant.required_tests 重放成功、最新 grant 的集合仍是当前 impact 子集时，Gate/当前入口必须调用原校验器并报覆盖不足。每个历史维护轮次 NEW closure 必须先复算，不能把首个 legacy 边界传播到后续 OLD。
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

- 原生collector命令采用绝对 `PYTHONPATH="$PWD/src:$PWD/tests"`、`python3 -B -m pytest -q -p no:cacheprovider` +显式文件/节点；每条带对应 `--covered-test`。先记录批次，再运行，不拼全仓。P-003 依次单独收集 decision、evidence_validator、proof_history 完整文件，再单独收集 schema 兼容对；P-005/P-006 按各自拥有文件分批。每批外层180s留落盘余量，超时保留回执、诊断后只补缺失，不能并发或静默提预算。

P-003 完成相应增量后的精确示例（本轮不执行；RED 时用同一命令替换成实际已存在的新测试 node，并保留文件级 covered-test）：

```bash
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli evidence run --type unit_test --scope related --covered-test tests/test_decision.py --command "python3 -B -m pytest -q -p no:cacheprovider tests/test_decision.py"
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli evidence run --type unit_test --scope related --covered-test tests/test_evidence_validator.py --command "python3 -B -m pytest -q -p no:cacheprovider tests/test_evidence_validator.py"
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli evidence run --type unit_test --scope related --covered-test tests/test_proof_history.py --command "python3 -B -m pytest -q -p no:cacheprovider tests/test_proof_history.py"
PYTHONPATH="$PWD/src:$PWD/tests" python3 -B -m harness.cli evidence run --type unit_test --scope related --covered-test tests/test_finding_schema.py --covered-test tests/test_schema_resources.py --command "python3 -B -m pytest -q -p no:cacheprovider tests/test_finding_schema.py tests/test_schema_resources.py"
```

- 新测试与publication kill矩阵耗时未知，使用小节点组实测后确定限时；现有相关文件历史耗时只能作参考，不能当当前证明。外层留回执落盘余量，不擅自提高native预算。
- assertion/setup/collection/timeout/partial任一出现停止调度，保留实际结果后诊断；错误夹具不当产品RED。别重跑整个成功集合。
- canonical目录可表达性不过、授权不精确、source/HEAD/index变化、历史预算超限、未知writer/待恢复记录，均不继续业务维护实现或自动换方案。

## 规格映射与计划审阅状态

- 原 v5：§3–6→P-002/P-003/P-005；§7→P-002/P-003/P-006；§8/8.1→P-004/P-005；§8.2→P-001已完成设计检查及P-004实际实现；§9→P-006；§10→各任务和P-007；§12→全局状态/预算。
- 目录补充 v3 全文和 §8 七细化继续由原 P-004 全清单负责，本修订仅补 wire DirectoryBefore 到既有内部类型的精确转换；不改变 v4 恢复/namespace/capability 协议，不重新批准或改写历史批准主体。
- 授权补充 v4：§2/§3→P-003A 与 P-005 的唯一选项/完整 Preview；§4→P-003C（首个legacy/每轮维护重放）及P-006（最新当前impact）；§5→P-005 三分支及P-006历史目录重放；§6→P-003B/C；§7→P-003C/P-005预算；§8→增量准入/修改面；§9每组反例均有上述明确任务；§10停止边界贯穿本计划。
- 特别接线：悬挂 recommendation+user_override 在 P-003A 通用消费、P-003C 历史、P-005 当前 apply 分别有明确断言；Schema 混合选项覆盖未选位置；Gate absent 历史重放与成功重试分属 P-006/P-005，不能互相冒充。
- native P-001/P-002 COMPLETE、P-003 IN_PROGRESS 是事实，不把本计划里的 checklist 当已执行或机械同步回旧 Markdown。原 BEGIN/sequence/receipts 不动；P-003 新增修改面准入仍待证明，若 native owner 无合法 active-surface 登记能力就停，不扩通用API。
- 同一 executor 自查计划的规格覆盖、接口/类型、Review Focus 和比例；这不是独立实现审查。产品变化后现有证据正常陈旧；最终仅在源稳定后按22文件完整 required union 及离线打包补当前证据，不把计划文档自检计入产品测试，也不默认重跑所有历史成功批次。
- **本 v5 计划尚未批准。** v4 的结论为修改后复审，获批对象仍是授权补充 v4 全文/摘要；下一步请用户/指定审查者复审本计划。审查批准、合法 native 修改面准入之后才按 P-003A 开始增量，仍不执行真实 Finding 维护、Gate/DONE、存储操作、commit/push/release。
