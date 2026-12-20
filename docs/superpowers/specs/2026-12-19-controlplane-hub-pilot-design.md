# 控制平面 hub 减法试点（短设计）

状态：用户已确认本设计、实施计划与 Native；实现后按用户明确要求将五文件差异应用到主工作区 `main`，重新验证166 PASS、Ruff/diff通过。后续直接在 main 工作；无提交、合并或发布授权。隔离树仅保留备份。

## 目标与试点

保留外部命令兼容，将一条内部命令链从动态全局 hub 改为显式依赖。先验证做法是否减少维护成本，再决定是否推广。

选择 `harness evidence plan`，即 `commands/tasks_impact.py:cmd_evidence_plan` 的普通诊断与 preflight 两个分支。理由：覆盖 root、输出、错误处理和 CLI 路由，但不直接改写任务或发布产物，比 authorize/classify/new 试点风险低。下游显式 `--probe-launcher` 仍会执行用户选定程序；本设计不把它改为只读，也不改变任何执行许可。

## 方案比较与选择

- **A：只删一行动态异常查找。** 改动最少，但 cp_harness_root/cp_print 仍反向依赖 hub，无法验证真正解耦。
- **B：公共 facade 解析兼容点，内部接收具体输入。推荐，符合已确认方向。** 保留现有 CLI 和 controlplane 入口；仅传工作根目录与输出函数，其余直接使用所属模块。
- **C：全模块依赖容器或批量重写。** 试点过大，引入新框架，拒绝。

用户先确认“保留外部兼容、只清内部耦合”的方向，再确认本设计；采用 B，具体试点与兼容边界如下。

## 具体改法

1. `controlplane.cmd_evidence_plan(json_output, *, preflight_request=None)` 保留原调用形式及 `__all__` 名称，由重导出改为显式薄 facade。
2. facade 继续调用现有 `controlplane.harness_root()`，使用与 cp_print 相同的 `controlplane.print` 覆盖/内置 print 回退规则，再将 root 和输出函数交给 `tasks_impact` 实现。
3. `tasks_impact.cmd_evidence_plan` 保留现有位置参数和 preflight_request，增加可选 keyword-only root/输出参数；未传时使用共享目录名常量与内置输出，不通过 controlplane 兜底。既有导入路径和无注入调用仍可使用。
4. 函数内部不再使用 `_cp()` 或 cp_* 包装；直接使用现有 `plan_evidence`、`run_preflight` 和 `quality_gate.AlignmentRepairRequired`。保持适当的局部导入，不新增模块或 eager 加载链。
5. 保持普通分支异常捕获、错误文本、stdout/stderr、JSON/YAML 格式及退出码；preflight 分支的异常仍按当前外层 CLI 规则处理，不顺手扩大 try/except。
6. 其他 commands、共享 _common、load/save/admission/publication 一律不改。

## 兼容边界

保留：CLI 参数；controlplane 命令签名；harness_root 与输出覆盖；其他命令的既有 hub/monkeypatch 行为；evidence plan 下游报告、错误和执行限制。

不再让本函数通过“替换 controlplane 上整个 quality_gate 模块对象”改变内部异常类型；测试应在真实所属模块注入。此项是内部 monkeypatch 接缝调整，必须显式记录，不能宣称所有任意全局替换行为都完全兼容。真实域异常类型及生产错误行为保持不变。

直接导入 `tasks_impact.cmd_evidence_plan` 的旧调用形式保留，但若外部调用方依赖它反向读取 controlplane 的 monkeypatch，应改走公共 facade。本仓库搜索只发现 CLI 调用 controlplane 入口，不能据此证明仓库外无人依赖；若需要连这类内部 hook 都保留，应暂停重新确认范围，而不是增加第二套动态兼容机制。

## 测试与验收

实施时先补特征测试，再改实现：
- 公共 facade 使用自定义 root；保留输出覆盖；命令名称、导入路径可用。
- 内部函数显式 root/输出即可独立调用，不依赖 controlplane 的替换。
- 普通 JSON/YAML 成功、ContextBuildError、AlignmentRepairRequired、其他已捕获来源/渲染错误，保持输出通道和退出码。
- preflight 请求不丢字段、0/1/2 退出码透传，异常不新增吞噬；不新增 probe、测试或业务执行。
- 沿用真实 CLI 临时仓库测试，核对报告和受保护元数据字节；现有 pending 拒绝、freshness、无自动恢复测试保持。
- `test_version_consistency.py` 中禁止静态协作者的 AST 检查，仅对本函数调整；其他未迁移函数仍检查。新增针对试点的无 hub 反向引用断言，不能整段删掉全局护栏。

相关回归优先覆盖 test_evidence_plan、preflight 相关文件及 CLI/版本一致性相关用例，命令级设置源码 PYTHONPATH，避免子进程测试误用已安装包；精确选择由后续实施计划列出。不跑全量测试，不把此前 117 项通过当成本试点的验证。

成功标准：原公共入口行为保持；试点函数体无 `_cp()`/cp_*；新增依赖仅 root 和输出；无新 DI 容器、通用框架或持久化表示。不以全仓行数下降或速度提升作为验收承诺。

## 非目标与止损

不动 Context/Plan/证明历史/存储协议；不改变授权、freshness、Gate、发布恢复、默认风险；本轮不顺带删除 Protocol，也不扩展到第二条命令链。

若发现必须抽取 task repository、移动共享异常、修改多个业务模块才能保持兼容，停止扩散并重新评估。回退只撤本试点源码和测试改动，不触碰 `.harness`、用户文档或历史产物。

设计确认后再写实施计划、选择隔离工作区并执行。无 commit/push/发布权限；本设计不要求自动提交文档。
