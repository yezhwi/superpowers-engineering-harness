# Terminal Finding Proof Maintenance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, after this plan is reviewed. Steps use checkbox (`- [ ]`) syntax for tracking. No Codex or nested reviewer dispatch.

**Goal:** 为同一白名单任务内的 VERIFIED/CLOSED adversarial Finding 提供显式、可审计的跨 HEAD 证明维护，不改变生命周期或当前证明严格性。

**Architecture:** 用独立维护 owner 分离历史来源与当前证明；原 Gate 对带维护字段的 Finding 互斥改走该 owner 的验证入口。事件按明确引用放入 proof-maintenance 命名空间，首次目录必须与 Finding/事件属于同一 owned publication。先做发布协议可表达性检查，无法满足即停止回设计审查。

**Tech Stack:** 现有 Python、Path/hashlib/json、YAML/jsonschema、source_access、Decision、publication/journal/recovery；不加依赖。

**Spec:** `docs/superpowers/specs/2026-11-02-terminal-proof-maintenance-design.md`，冻结 v5 原始字节 SHA256 `a7b8cdfd8e227797a541891c77db50eb7a2cdbf148f040c6c336abe63ee9d711`。批准来源与最新暂停要求另见计划外的 `docs/superpowers/specs/2026-11-02-terminal-proof-maintenance-approval-record.md`；本计划不自行证明或授予批准，不修改冻结副本来消除状态文字。

**Task:** TASK-120，基线 `5c1f80f9a34c80c07a2dcd2763800c908c4fe69d`。已创建、分类 Q3/STRICT，目前保持 SPECIFYING；未开始业务实现或测试。

**Execution status: PAUSED.** 最新审查对批准来源提出异议，并明确禁止按本计划开工。待用户澄清来源并批准本计划前，P-001 及后续全部不执行；不以已存在的任务或 Decision 当作开工许可，也不擅自撤销/重置这些历史记录。

## Global Constraints

- 仅 IMPLEMENTING / VERIFYING / REVIEWING 任务；仅当前 task_id 下 adversarial、VERIFIED/CLOSED；其他状态、归档/跨任务/诊断类拒绝。
- Finding 1MiB；单事件 4MiB；最多 64 次维护；一次验证去重历史载荷 32MiB。现有闭环单份 4MiB/合计 16MiB、批次 2–64 不变。超限只拒绝。
- 不变：Finding 生命周期、原 verified_at/confirmed_at、RED 引用、测试节点、身份/场景/严重性/修复事实、既有 critical 审批；不自动补批或按新证明重绑审批。
- 回归文件路径取 `regression_test.path.split("::", 1)[0]`，校验仓库边界后读取整个文件原始字节计算 SHA256，不取节点名或函数切片。允许同 HEAD 的非严格祖先关系；历史 RED 不是当前执行证明。来源查询只读 Git，禁止 checkout、fetch 和执行旧树。泛用 validate_evidence 默认 HEAD/新鲜度规则不改。
- 事件仅 `.harness/proof-maintenance/<32hex>.json`；独立 schema；不得进入 evidence JSON 扫描或伪装证据 envelope。
- 首次 fixed 单级目录 owned/no-follow/no-replace mkdir 与 Finding/事件同事务、同回滚；不得预先 mkdir、独立初始化提交或激活 storage 来绕行。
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
- `src/harness/{transaction,publication_journal,transaction_recovery}.py`：仅 P-001 获准放行后，补设计 §8.2 所需的同事务目录能力；具体 wire 格式必须先过停点审查，不能在代码里临时决定。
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

**Files:** Read `src/harness/{transaction,publication_journal,publication_fs,transaction_recovery}.py`；检查 `tests/test_publication_journal.py`, `tests/test_transaction_recovery.py`；输出外部可审阅的 capability note，不改产品。
**Interfaces:** 输入设计 §8.2；输出明确 `CONTINUE` 或 `STOP_DESIGN_REVIEW` 及证据，不把缺 API 当作已通过。

- [ ] 逐项映射：缺失目录意图记录、创建/no-replace/身份持久化、未确认创建窗口、父 fd、Finding/事件原子性、提交与反向回滚、恢复 reader 能力、旧 journal 兼容。
- [ ] 明确当前事实：Member 只有 path/expected/payload；v2 journal 为普通文件并要求 canonical 父目录已存在，现有 API 没有 owned mkdir 成员。storage journal 的 mkdir 不等于普通 publication 已支持，也不授予运行 storage 的权限。
- [ ] 在临时模型/只读检查中证明是否能在**已批准语义内**用现有 publication 协议表达整组操作；不创建真实 canonical 目录，不执行真实维护，不伪造测试 RED。
- [ ] 若需要尚未审阅的 journal 格式、reader capability 或目录身份恢复约定，输出 `STOP_DESIGN_REVIEW`，列缺口，停止 P-002 及以后。先补充协议设计并获用户审查，不把“必须补齐能力”解读成任意新协议授权。
- [ ] 只有上述映射和所需补充协议均获认可，才登记后续任务。**本计划不预先宣称该停点已通过。**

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

### P-004：同事务 owned mkdir 与中断恢复（受 P-001 停点约束）

**Files:** `transaction.py`, `publication_journal.py`, `transaction_recovery.py`；test `tests/test_publication_journal.py`, `tests/test_transaction_recovery.py`, `tests/test_publication_publish.py`，新增 `tests/test_proof_maintenance_publication.py`。
**Interfaces:** 具体 directory member/wire/recovery 签名由 P-001 补充设计冻结后填写；**未冻结前不得实现本项**。必须保持现有 publish owner、outcome/expected sources 契约。

- [ ] 先写断言：首次不存在目录时原子创建固定目录+事件+更新 Finding；dry-run 无写；预存真实目录不归本事务所有；软链接/文件替代拒绝。
- [ ] 证明目录、Finding、事件同一写集合/同一提交与回滚；不得先预建或单独提交空目录，不借 stage 的目录创建冒充 canonical 创建。
- [ ] 精确 kill/fault 点覆盖 mkdir 前、mkdir 后但持久身份不足、ACK 后、文件替换中、callback/commit 前后。身份不足拒绝；已确认空 owned 目录才撤销；已有目录和未知成员不删。
- [ ] 保持普通文件旧 manifest/恢复原行为，未知协议拒绝；无需真实 `.harness-store`，不引入 copy/delete 迁移或泛化目录服务。
- [ ] 本项失败回 P-001 设计停点，不通过修改测试预建目录“修好”。

### P-005：维护 owner、精确授权与幂等 CLI

**Files:** Create `proof_maintenance.py`, `tests/test_proof_maintenance.py`；modify `cli.py`, `controlplane.py`。
**Interfaces:** 实现文件边界中三条 owner API；复用 P-002/P-003 校验与 P-004 原子能力。CLI 仅解析、调用、渲染稳定结果。

- [ ] 测试仅3任务状态/2Finding状态/category/task_id准入，其他全拒绝；preview 不创建目录/文件/Decision。
- [ ] 验证 `--reason` 和两个 owner reason 参数贯通：缺失、非字符串、空/全空白拒绝；只改原因必须改变 preview hash，原 Decision 不能授权改变后的请求。原始原因字节进事件，不静默裁剪后沿用旧授权。
- [ ] 对首次 apply 的原 Finding SHA、origin、目标 HEAD/workspace、canonical 证明集合、required 集、整个文件 SHA、operation/preview、accepted selected Decision 做单变量错误断言；不能自动接受 Decision。
- [ ] 单独 pin 设计 §8.1 的完整 `key_input` 固定字段：协议版本、operation_id、task_id、Finding id、目标 HEAD、workspace、GREEN规范ref/rawSHA、原证明种类、完整规范闭环列表、Decision id/选项/accepted原始字节SHA、原preview hash、required_tests SHA、整个回归文件SHA。每次只删掉或改变一个字段均应拒绝/改变键；尤其不可漏绑整文件摘要、Decision摘要或preview。只调换输入成员顺序不改变规范键。
- [ ] 明确测试预览在 Decision 接受前即可生成，**不包含未来 accepted Decision 原始字节摘要**；Decision 接受后必须反向精确绑定同一 preview hash。更改 preview 后旧 Decision 拒绝；accepted Decision 原始字节摘要只在接受后进入事件/重试键，不能通过把自身摘要塞回 preview 形成循环。
- [ ] 先写成功后原 operation/preview 重试测试：发布后 Finding 与 before-SHA 已不同仍应返回原结果；同集合换序相同；逐字段错误键/非最新操作/Decision字节漂移/输出投影漂移/新鲜度漂移拒绝。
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
- **未决实施前停点**：当前regular publication v2无mkdir成员；P-001不是已通过。若需要新的未审协议字段/恢复语义，先形成补充设计并回用户审查，不能把P-004的条件性步骤当无条件批准。
- 本计划尚未批准，且最新审查明确暂停开工。需先由用户澄清计划外批准来源记录、审阅本轮补项，之后才能考虑执行 P-001；不把设计批准或 DEC-055 当作计划批准。
- TASK-120 保持 SPECIFYING；未开始 P-001、业务实现或新测试。本轮仅修改本计划并新增计划外来源记录，冻结规格副本字节不变，不改 native 状态/Decision。
- 本轮补项：显式 reason 参数/CLI、固定重试键逐字段负例、preview/Decision 无循环绑定测试、旧 current-HEAD RED 零调用探针、首个 `::` 文件路径提取及只读 Git 限制。未扩大产品范围。
