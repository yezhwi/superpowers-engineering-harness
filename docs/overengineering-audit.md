# 全仓过度设计审计

## 最终全仓回归：6,196 项通过

修复 9 项基线失败，仅调整测试：证据采集按实际发布状态和执行入口注入故障，子进程显式加载仓库源码，投影测试补齐执行记录并对齐版本 6。任务替换检查旧目录中的文件身份，清理故障精确注入持有者关闭的目录描述符。Scope 连续退役为不同义务分别建立决策主题，保留冲突检查。使用 pytest 默认临时目录策略，单次运行 6,196 项全部通过（6,548.40 秒）。

## 全仓回归：恢复 task escalate 兼容入口

默认临时目录保留策略下，190 个测试文件分 13 批运行，6,186 通过、10 失败。与 `5530428` 对照，9 项在旧代码同样失败（证据 4、投影版本 1、任务保留与清理 3、范围迁移 1）。`task escalate` 的异常注入测试仅在重构后失败：动态拼接的替换名未被先前统计发现。恢复 `_cmd_task_escalate_locked` 的动态调用，保留原断言。修复后重跑 10 项，剩余 9 项与基线失败清单一致；相关 520 项通过，未再跑全套。

以下为阶段快照；同模块兼容调用由当时统计的 3 处修正为 4 处，涉及 3 个函数。

## 复审后续：静态导入漏检已修复（基于 886d443）

`tests/dependency_closure.py` 使用标准库解析相对包名，并检查导入的子模块候选是否对应本地 `.py` 文件。复用相同源码与入口，递归可见的本地模块依赖对从 142 增至 199，原有依赖对无丢失；检查的非适配器模块从 33 增至 35。此前的 47 对只在旧遍历范围统计，递归展开后共新增 57 对。

`alignment` 纳入正常源码检查。`publication_journal` 作为文件发布与恢复适配器，当前闭包内仅由两个 Plan 发布模块直接导入；两者仍受检查。新增反例进入 CI，并检查 Gate、Plan 核对、Context source 和 Alignment 不直接导入该适配器。仅为静态检查，不解析动态导入及包初始化时的任意重导出，不替代运行时读权限。相关回归 208 项通过。

## 第二轮全仓复审：main 工作区对比 5530428

**结论：停止以行数和 `_cp()` 数量为目标的批量重构。静态导入漏检的修复见文首。** 本轮只做复审与文档更新，未修改运行时、测试、持久化状态或产品契约。下方各专题保留了首次审计的证据和后续修正。

### 实际变化

| 口径 | HEAD | 工作区 | 差值 |
|---|---:|---:|---:|
| `src/harness` Python 文件 | 105 | 104 | −1 |
| 运行时 Python 行 | 36,055 | 35,599 | −456 |
| `tests` Python 行（含新位置的检查器） | 71,200 | 71,713 | +513 |
| 两者合计 | 107,255 | 107,312 | +57 |
| commands / Context / Plan / 两个 proof 模块行数 | 3,737 / 3,214 / 3,240 / 2,218 | 3,641 / 2,968 / 3,124 / 2,187 | −96 / −246 / −116 / −31 |
| commands 中实际 `_cp()` 调用节点 | 447 | 356 | −91 |
| 其中经 hub 调用本模块函数 | 48 | 3 | −45 |
| `controlplane.__all__` 总数 / 私有名 | 141 / 36 | 141 / 36 | 不变 |

口径：枚举 HEAD 与工作区 `*.py`，按文件行数统计；工作区包括未跟踪的 `tests/dependency_closure.py`（188 行）。运行时下降的 456 行中，194 行来自旧检查器移出；其余净减 262 行。初审的 448 是文本匹配，含 `_cp` 定义；本表用 AST Call，不代表运行频率。同模块指 `_cp().名称` 中名称也在当前文件顶层定义。Schema 仍为 34 份、3,888 行。没有证据表明全仓体积或执行耗时显著下降。

**真正减少的维护点**：任务新建和恢复共用归档及重置路径；Plan 只维护一份语义指纹和用例索引，同一条目核验复用新鲜记录；架构冻结只解析一次模式；Context 清单不另写筛选规则；证明维护复用任务归属、必测项和文件身份检查。仍有 356 个 hub 调用节点，生命周期与 Alignment 合计占 194 个。保留显式替换测试约束的 `_cmd_task_classify_locked`、`_verify_record` 三个调用点，不以局部别名或批量注入伪造解耦。

### 新发现与处置顺序

1. **优先修复静态检查漏检，不扩展为通用 Python 解析器。** `tests/dependency_closure.py:_imports` 对 `from harness import side` 只产生 `harness`，对顶层模块的 `from . import side` 返回空集合。在临时根下放置未声明、含直接 I/O 的 `side.py`，仅切换 `quality_gate.py` 的导入写法：前两种通过，`from .side import value` 和 `import harness.side` 均被正确拒绝。HEAD 版同样漏检，并非检查器迁移造成。此结论仅限静态检查，不等于运行时越权。

   在原遍历触达的 33 个非适配器模块中，补看上述包级导入可再识别 47 个唯一的本地模块依赖对，**其中 5 对指向未声明的两个模块**：`context.source`、`quality_gate`、`plan_reconciliation` → `alignment`；`plan_lifecycle_publication`、`plan_surface_publication` → `publication_journal`。这不是递归展开后全部依赖的数量。前者需要实际检查其闭包，后者承担文件发布，包含直接 I/O；不能简单把两者都加入免检名单。先写导入别名和未声明 helper 的反例，再核查可达路径、区分只读与发布职责。

2. **已完成：Context 引用片段匹配。** `context/integrity.py` 的本地文件和归档引用共用 `_fragment_count`，逐层统计嵌套映射和列表中的 ID，不再收集匹配对象。仍要求恰好匹配一次。路径防护、归档身份、`sha256:` 片段、错误映射保留在各自入口。补充真实归档的嵌套唯一、缺失、重复 ID 及摘要用例，相关回归 175 项通过。

3. **暂缓合并相似但后果不同的分支。** `quality_gate.py:1067,1150` 两种验证对坏 JSON 的处理不同：需求抛 `InvalidHarnessState`，不变量记录 `EVIDENCE_MISSING`。`proof_maintenance.py:1004,1101` 两次检查目标目录后，一处比较原始身份，另一处要求目标不存在。`transaction_recovery.py:223,258,309` 只读准入和主动恢复共享清理模式但异常策略不同；恢复入口与被调函数还重复检查布局，不能在没覆盖并发替换窗口时删除。`plan_surface_append.py:166` 与 `plan_surface_publication.py:26,239` 存在双向导入；下一次修改发布协议时再评估只读历史校验归属，不为消除环形图增加通用层。

4. **明确止损边界。** 唯一最小覆盖拒绝有 `2026-09-29-v0210-plan-reconciliation-p2-design.md` §5.4 与 `2026-10-10-control-plane-contract-repair-design.md` 依据；Context 第二次提交前拒绝必须回滚。不得用历史授权替代当前 Gate，也不能把普通文件发布、目录所有权、跨根存储恢复合成一个默认写入流程。改变这些保证需要单独产品决策。

### 本轮验证

跨模块定向回归 193 项通过（68.57s）：状态机、依赖闭包、Plan 自动选证、Context 片段、存储引用与准入、事务恢复、选定的锁清理、双验、Gate 和 hub 兼容测试。全仓 `python3 -m ruff check src tests`、`git diff --check` 通过。上述导入漏检由独立临时反例复现，不在这 193 项内。各轮用例有重叠，不相加；未运行全仓测试、性能基准或独立评审。提交前需确保原检查器删除和新文件一起纳入。


## 初审范围与口径

初审基于 HEAD `5530428`。盘点完整源码树，重点深读 CLI/controlplane/commands、Gate、Context、Plan、证明历史、发布和存储调用链及相关测试；不是逐行安全审计，也未验证所有功能。未修改业务源码、测试或 `.harness` 状态。

衡量标准：抽象是否隐藏复杂度；是否存在真实变化点；维护一个事实需同步多少表示；新增机制是否解决真实风险，还是补偿另一条过强的内部规则。文件长、测试多、函数多不单独构成过度设计。

初审规模（本地源码统计，排除 Python 缓存）：

| 范围 | Python 文件 | 行数 |
|---|---:|---:|
| src/harness | 105 | 36,055 |
| Plan（plan_*.py） | 9 | 3,240 |
| Context | 14 | 3,214 |
| Publication + transaction/recovery | 6 | 2,907 |
| storage | 7 | 2,766 |
| proof_maintenance + proof_history | 2 | 2,218 |

另有 34 份 JSON Schema / 3,888 行；tests 目录排除缓存约 71,314 行。子范围并非完整、互斥的业务成本统计，不宜直接相加得出可删除比例。

## 总结

项目不是典型“接口/工厂/继承太多”。主要问题是：**一个控制开发流程的工具，内部逐渐演变为多个需要独立授权、回放、证明和恢复的小型工作流系统。** 最明确的结构问题是为旧测试保留全局 hub；最大潜在减法是降低证明与计划的重复治理成本，而不是继续拆函数。

## 一、明确或高置信度的冗余

### 1. 为 monkeypatch 保留动态控制平面 hub（首要）

最新复核：Alignment 之后继续清理同模块反向调用，23 个 `_cp().本模块函数` 调用点只保留 3 个（任务分类、需求和不变量验证，均有显式替换测试）。其他别名仍可导入调用，但替换别名不再改变内部调用。外部模块协作者仍经 hub 解析。`task new` 和 `task recover` 已共享归档与重置实现；绑定存储仍交给原有 turnover 协议。以下规模为初审基线。

证据：
- `src/harness/commands/_common.py:1-89` 明确说明动态查 controlplane 是为保留 monkeypatch 行为，并提供 cp_load_task/cp_save_task/cp_impact 等一行转发。
- `src/harness/commands/tasks_impact.py:136-154` 展示外层命令经 `_cp()` 回调已拆出的内部命令，再继续动态查 risk/workspace 等协作者。
- `src/harness/controlplane.py:466-606` 重导出 command、私有 helper、依赖模块；`__all__` 共 141 项，其中 36 项以下划线开头。
- commands 中共有 448 个 `_cp()` 调用表达式（静态文本计数，不是运行时调用次数）。
- 审计时 `tests/test_version_consistency.py` 用 AST 禁止 command 函数静态加载 hub 协作者，连本模块定义、被 hub 重导出的函数也受限。
- 后续：区分本地函数与外部协作者。Alignment 本地函数不经 hub 回调，原私有导出仍可调用；依赖 `controlplane` 替换这些私有函数来拦截内部调用不再有效。外部协作者、任务读取、输出、发布准入继续动态解析。生命周期直接消费冻结事实，架构模式与旧封印引导使用同一次配置读取。`alignment_contracts.py` 中 `_cp()` 表达式从 111 降至 84，非运行时测速。

问题：物理文件拆分了，逻辑依赖没拆。实现查找与测试配置都围绕可变全局命名空间；公共兼容层向内部反向渗透。

精简方向：保留有真实调用方的公共 facade；内部直接依赖所属模块，或仅在必要处注入 root/副作用函数。不要再造通用 DI 容器。替换“必须动态访问”的测试，保留命令行为和失败注入测试。需先确认外部 Python 调用方兼容范围。

### 2. 自动选证明追求“唯一且最少”，超出“证明充分”

证据：`src/harness/plan_automation.py:22-96` 设置最多 16 candidates/atoms，折叠覆盖集合，枚举组合，遇到多个最小解报 `PLAN_AUTO_PROOF_AMBIGUOUS`。

问题：两组有效回执都覆盖同一验收要求，并不意味着证明不充分。这里把内部选择偏好升级成拒绝自动操作的规则，再引入组合搜索、上限和歧义处置。

精简方向：若产品只要求有效且覆盖充分，按固定顺序选择、允许冗余证据即可；不必保证最优。若“有歧义必须由人选”是明确的产品需求，可保留手动路径，但需要说明它保护的具体语义。此建议改变自动选择契约，不是性能缺陷结论。

### 3. Context 派生结果承担了多份持久化和重复验证成本

证据：
- `src/harness/context/store.py:21` 存 current/manifest/evidence 三份文件。
- `:68-69` manifest 由 current 的字段构造；`:113-117` evidence 从 document 和 integrity 结果构造；`:160-175` 读取时再派生并比较。
- `:128-137` 发布后 finalizer 连续调用两次完全相同的 validate_published。
- `src/harness/context/integrity.py:343-417` build 与 validate 分别做 capture、权威加载、投影校验、freshness 复查。

问题：派生视图维护了额外发布成员和校验路径；修改投影字段会牵动多份表示。同一校验再执行一次，不会消除外部编辑器在最后一次检查后写入的窗口。

复核结论：保留三文件格式。运行时代码中未找到绕过 store 单独读取 manifest/evidence 的业务消费者，但不能排除仓库外使用者。manifest 是 current 中 manifest 加 context_hash；evidence 补充生成时间、完整性结果和纳入记录，不能证明 Agent 已消费。`tests/test_context_cli.py` 覆盖缺失、篡改与混合快照拒绝；`tests/test_publication_finalizers.py` 覆盖第二次检查拒绝和崩溃恢复。删文件或删第二次检查都不是无损重构。

已实施：清单从 control 与 working 计数，不再重复维护风险筛选规则；验证时用权威来源独立重建的预期投影，不能靠改清单后重算哈希通过。生成时直接返回投影和源数据，去掉私有 `_retain_source` 回调与单元素列表；序列化结果直接作为发布工件，不再维护额外 payloads 映射。

### 4. 未被消费的接口与仅测试使用的治理器留在运行时包

证据：
- `src/harness/context/model.py:42-43` 的 ContextSource Protocol 全仓仅定义，实际 loader 直接使用 FileContextSource。
- `src/harness/context/integrity.py:26` 的 ContextIntegrityChecker Protocol 全仓仅定义。
- 初审时 `src/harness/context/dependency_closure.py` 只被测试使用。现已移到 `tests/dependency_closure.py`，构建 wheel 确认未分发。ENTRIES、ALLOWED、ADAPTERS、FORBIDDEN 与初审版本集合/映射完全一致。

已删除两个未消费的 Protocol，保留实际使用的 ContextSelector。版本一致性测试只在基础依赖检查中执行一次全树闭包扫描，专项负例仍在。AST 检查不是运行时沙箱证明。旧内部模块导入路径不再提供。

### 5. 研发实验进入核心命令面

证据：
- `src/harness/benchmark.py` 1,438 行，包含 corpus/architecture fixture 校验、实验比较、指标汇总和验收。
- `src/harness/cli_parser.py:473-511`、`src/harness/cli.py:422-448`、`src/harness/commands/reviews_evidence.py:323-420` 把实验工具接入正式 CLI。
- 初审时 `controlplane.py` 顶层导入 benchmark。现沿用 CLI 的模块 `__getattr__` 按需加载，保留 `controlplane.benchmark` 与命令导出。普通导入不再加载实验实现；未测量启动耗时。
- `benchmark compare` 不再在命令层重读 YAML。比较与验收共享同批原始夹具，`compare_benchmarks()` 默认不加验收字段，CLI 显式请求 `include_acceptance=True`。外部替换此函数的测试桩需支持该关键字。

精简方向：若基准仅用于开发本产品，迁至 benchmarks/scripts 或独立开发入口；从核心 controlplane 移出。若客户确实依赖该 CLI，则先做兼容过渡，不能直接删公开命令。问题是职责和分发范围，不是“不该做性能测试”。

## 二、高成本候选：先确认保证，再做减法

### 6. Plan 从检查清单演变成第二套工作流引擎

证据：
- `src/harness/plan_execution.py:10-25` 独立维护 PENDING/IN_PROGRESS/BLOCKED/COMPLETE/SKIPPED/SUPERSEDED 和转换表。
- `:153-210` 回放 sequence、transition、fingerprint、proof receipt。
- `src/harness/plan_reconciliation.py:586-769` 重验 item、Decision、合同引用、保护路径及最新证明；整个文件 1,605 行。
- `src/harness/plan_versioning.py`、`plan_surface_append.py`、`plan_surface_publication.py` 为修改计划路径增加版本事件、预览、授权、发布、重试和恢复。

成本：task 状态、Plan item 状态、finding 状态、证明状态一起进入 Gate/Context/CLI；计划调整变成控制面变更项目。

判断：Q3 明确要求逐项推进时，子状态机有价值；不能笼统删掉。若多数任务只需要最终核对，优先让该路径只维护 item disposition 和证据引用；严格历史回放限定在确有需求的模式。v1/v2/v3 兼容尽量集中在读取/显式迁移位置，避免业务分支到处感知。

### 7. 为终态 Finding 换一份新证明，长出完整历史维护系统

复核：历史回放验证当时的授权和测试义务；当前 Gate 按当前 HEAD、工作区、impact 和审批要求判断。不能用其中一个结果替代另一个。`proof_maintenance.py` 已合并必测项校验和排序、回执的可选任务标识检查、文件内容与设备/inode 比对，并去掉纯转发 `_preview`。各阶段仍自行读取、执行预算限制并复查原始文件身份；首次授权读取保留独立的 `PROOF_MAINTENANCE_GRANT_INVALID` 语义。不改变 `proof_history.py` 的历史规则。

证据：
- `proof_maintenance.py` 1,298 行、`proof_history.py` 920 行。
- `src/harness/proof_history.py:630-777` 校验事件链、原始/不可变 finding、base64 快照、前后 GREEN/closure 回执，再语义回放。
- `src/harness/proof_maintenance.py:38-101` 维护操作绑定精确选定的 Decision、preview hash、operation id、源字节及 inode。
- 专用 `publication_owned_directory.py` 1,275 行。三个相关大测试文件共 11,051 行；这反映覆盖面和维护成本，不等于测试可删。

问题：需要区分“历史上缺陷已关闭”与“当前代码仍回归通过”。若把二者锁成同一个必须反复刷新且保留终态的对象，正常后续修改会需要修复证明的证明。

精简方向：先明确历史事实与当前有效性是否可以分离；保留不可变关闭事实，当前 regression validity 单独计算。若产品确实要求不改终态且完整认证历次换证，当前协议可能必要。任何精简都须保留授权、原始 RED/GREEN、证据真实性及所有权保护，不能用普通覆盖写替换。

### 8. 多套文件/目录发布协议，加上可选存储，复杂度传遍基础层

证据：
- 普通多文件发布：`src/harness/transaction.py:292-382` + publication_journal。
- proof owned-directory：`src/harness/publication_owned_directory.py:345-580`。
- 跨根目录协调：`src/harness/storage/journal.py:524-800`。
- 可选存储 admission 已进入 `transaction_recovery.py:121-126`、`:214-219`、`:269-276`，archive 支持进入 source_access，storage journal 进入 `workspace.py:551`。
- README 明确此候选仅支持 macOS、保留被移走 inode/字节，不提供 content CAS 或硬件断电通用保证。

判断：这已经是文件型事务/历史存储引擎的复杂度。但多协议处理对象和原子边界不同，不能凭相似命名合并成一个万能引擎。

精简方向：首先问是否必须支持外部编辑器并发改写控制面文件、保留原 inode/打开 FD 后续写入、任意阶段进程死亡、跨任务历史原位引用。若全部必须，复杂度确有来源；若控制面可收敛为 CLI 单写者、用户只编辑草稿并显式导入，才有机会大幅减少协议。属于产品契约调整，不建议在现有保证下裸换普通 rename，也不建议未经评估直接改 SQLite。

可选存储不等于可以完全不检查布局：已激活/损坏/未知状态必须被识别。可讨论减少未绑定路径对 archive/migration 具体实现的知识，而不是删除 admission。

## 三、不应误判为过度设计的部分

- `state_machine.py` 的显式转换表：小接口承载明确非法路径约束，是深模块。
- Gate 统一裁决、失败关闭、证据 HEAD/workspace/coverage 新鲜度：正是产品核心。
- product 与 control-plane fingerprint 分离：避免写证据导致产品证据自失效。
- 防路径穿越/符号链接、保护用户修改、失败不覆盖未知 inode：防止真实数据损失，不因小概率而删除。
- 收敛迭代上限和 NO_PROGRESS：防止 Agent 重复消耗。
- 普通与 FAST 路径分离：降低低风险任务负担，方向正确。

## 四、初审建议顺序（最新优先级见文首）

1. **先清低风险结构债**：未用 Protocol、动态 hub 的内部反向依赖、只为强制代码形状存在的测试；开发实验与核心运行时分离。
2. **再减少同一事实的多份表示**：Context bundle、重复评估；保留并发/故障保护与独立读取校验。
3. **再讨论产品规则**：Plan 是否需要逐项历史认证；自动证明是否需要唯一最优；Finding 历史关闭与当前有效性是否分离。
4. **最后动存储协议**：先定写者/编辑器/恢复模型和支持平台，再比较简化收益。不要为了“整洁”制造第四套通用框架。

衡量收益应看：完成同类任务的 CLI 往返数、需要同步的权威事实数、一次规则修改涉及文件数、真实故障恢复步骤、真实 Context 延迟。不能只以圈复杂度、文件数或总代码行数作为目标。

## 初审验证与限制

定向执行：

```bash
PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m pytest -q --tb=short \
  tests/test_state_machine.py \
  tests/test_context_dependency_closure.py \
  tests/test_plan_automation.py
```

结果：**117 passed in 5.97s**，exit 0。存在 pytest 清理历史临时目录时 Directory not empty 警告。

首次未显式设置 PYTHONPATH，83 passed / 34 failed；失败为 scripts 子进程无法导入 harness.state_machine/harness.harness_status。仅调整本次命令环境后上述组通过，未改代码或安装依赖。不把首次失败归因为架构缺陷。

未跑全量测试、未做性能基准、未执行产品数据迁移/发布协议故障矩阵；报告不构成删改机制后的等价性证明。

采用经验库“四问止损”标尺：真实场景、失败后果、复杂度成本、替代兜底。参考：《极小概率边界的架构减法与复杂度止损决策模式》。
