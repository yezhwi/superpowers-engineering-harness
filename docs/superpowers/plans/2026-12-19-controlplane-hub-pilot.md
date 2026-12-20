# Evidence Plan Hub Decoupling Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 仅解除 evidence plan 命令实现对 controlplane hub 的反向依赖，保持已确认的外部兼容。

**Architecture:** controlplane 保留公共 facade，在边缘解析 root 与输出覆盖；tasks_impact 接收具体参数并直接使用所属模块。普通诊断和 preflight 同步迁移，不改变下游域逻辑。

**Tech Stack:** 现有 Python >=3.11、pytest、PyYAML；不增加依赖。

**Spec:** `docs/superpowers/specs/2026-12-19-controlplane-hub-pilot-design.md`（用户已确认）。

## Global Constraints

- 只改这一条命令链；不改其他命令、_common、Context/Plan/证明历史/存储域实现。
- 公共 `controlplane.cmd_evidence_plan(json_output, *, preflight_request=None)` 的调用形式和 __all__ 名称不变；harness_root/print 覆盖保留。
- tasks_impact 旧调用形式保留；只新增可选 keyword-only root/输出参数。不新增 DI 容器、模块、持久化表示或执行权限。
- 普通分支捕获和 preflight 异常透传保持；JSON/YAML、stdout/stderr、错误文本、退出码保持。
- 不新增 probe/test/business 执行；已有显式 --probe-launcher 行为保持。
- 不再支持该内部函数反向读取 controlplane 上被整体替换的 quality_gate 模块对象；真实异常类和所属模块测试接缝保持。
- 实施前按 using-git-worktrees 检查隔离方式；保留当前未跟踪文档。不得自动清理、提交、push、安装依赖或修改真实 .harness。
- 当前没有专用子代理工具；推荐 Native 执行。最终若无法取得真正独立审查，明确标为自审，不伪称独立通过。

## Review Focus

1. root 解析本身失败：普通分支仍格式化为旧 exit 2，preflight 仍透传，不能因移到 facade 而改变异常边界。
2. 输出函数在成功渲染时抛错：普通分支的一次性 OSError 仍落入原有错误输出；preflight 不新增吞噬。
3. preflight_request 显式提供且 json_output=False：仍输出 JSON，传递同一请求，保留 0/1/2 退出码。
4. 内部默认 root/emit：旧直接调用仍工作，不读取 controlplane 的替换；可选参数使用 `is None` 选择默认值。
5. 局部迁移架构护栏：仅放行本函数的静态依赖，其他 commands 的动态兼容测试仍有效。

## 文件与接口

修改：
- `src/harness/commands/tasks_impact.py:cmd_evidence_plan`：内部实现和必要导入。
- `src/harness/controlplane.py`：新增同名薄 facade，移除对应同名重导出；保留 __all__ 项。
- `tests/test_evidence_plan.py`：添加命令特征测试、依赖隔离及参数透传测试，复用既有真实 CLI 测试。
- `tests/test_version_consistency.py`：局部迁移静态依赖护栏，添加试点无反向 hub 的检查。
- `docs/architecture.md`：只修正“所有命令内部均动态经 controlplane”的概括，说明唯一试点例外。

内部精确签名（`Callable` 可从 collections.abc 导入；类型注解沿用 postponed annotations）：

```python
def cmd_evidence_plan(
    json_output: bool,
    *,
    preflight_request: PreflightRequest | None = None,
    harness_dir: Path | None = None,
    emit: Callable[..., None] | None = None,
) -> int: ...
```

controlplane facade 不新增公开参数。内部默认 root 使用 `_common.DEFAULT_HARNESS_DIR_NAME` 构造 Path；默认输出为内置 print。facade 通过局部导入 tasks_impact 调用其函数，传入现有 harness_root() 与同 cp_print 规则解析的输出函数。quality_gate 异常通过所属模块解析，不从 hub 取类型。

---

### Task 1: 单命令链迁移及兼容验收

**Files:** 上述 5 个现有文件；不创建运行时或测试辅助模块。

**Interfaces:**
- Consumes：`evidence_plan.plan_evidence(harness_dir)`、`preflight.run_preflight(harness_dir, request)`，均保持原定义；`quality_gate.AlignmentRepairRequired`、`context.model.ContextBuildError` 保持原类型。
- Produces：公共 controlplane facade 原签名；tasks_impact 上述带显式依赖的签名。其他任务不存在，不推广本模式。

- [ ] **Step 1：隔离并记录基线。** 在隔离工作区带入已确认设计/本计划；读取现有仓库规则。确认源码 HEAD/工作区差异，基线运行 test_evidence_plan 与下面列出的两个 controlplane 兼容测试；失败先分类，不因本次任务顺手修历史问题。

- [ ] **Step 2：补特征测试并运行。** 在 test_evidence_plan 添加 `test_command_facade_preserves_root_output_and_exports`、`test_command_plain_error_boundary`、`test_command_preflight_request_and_exit_codes`、`test_command_output_failure_boundary`、`test_command_root_resolution_failure_boundary`。分别断言公共入口/导入路径可用、自定义 root、输出覆盖、普通 JSON/YAML 成功；ContextBuildError 原文和 AlignmentRepairRequired/OSError/ValueError/TypeError/yaml.YAMLError 的既有通用文案及 exit 2；preflight 收到同一请求且 json_output=False 时仍输出 JSON、0/1/2 透传、异常不被吞噬；普通成功输出首次 OSError 后只输出旧通用错误到 stderr，preflight 输出 OSError 透传。root 失败在普通/preflight 两分支分别固定原处理。使用最外层 domain 调用替身隔离命令格式化，已有真实仓库/CLI 测试不替换。

- [ ] **Step 3：新增解耦 RED。** 添加 `test_command_internal_explicit_dependencies_ignore_controlplane`、`test_command_internal_defaults_preserve_direct_call`。第一项显式传入 tmp_path root 与采集输出函数，把 controlplane.harness_root/print/quality_gate 替换为触发断言的哨兵，断言内部仍成功；第二项不传新增参数，在临时 cwd 验证旧调用使用共享默认 root 和内置输出。分别覆盖普通/preflight。运行新增选择器，确认显式参数尚不支持产生预期 TypeError RED，而非夹具错误。

- [ ] **Step 4：最小实现。** 按接口更新 tasks_impact 函数，删除函数体内所有 `_cp()`/cp_* 调用；在 controlplane 实现 facade，并移除同名重导入。必要 Path/Callable/共享常量导入保持局部性。特别处理 facade root 解析阶段的错误：普通模式沿用原异常分类、输出与 exit 2，preflight 模式透传；不得把 run_preflight 扩入普通模式的捕获范围。失败输出本身再失败仍按旧语义透传，不加重试/日志框架。

- [ ] **Step 5：迁移一处架构断言。** 在 `test_controlplane_cmd_evidence_harness_root_and_collaborator_monkeypatch_parity` 的静态协作者检查中仅豁免 `tasks_impact.py:cmd_evidence_plan`，保留其他函数规则。新增 `test_evidence_plan_pilot_has_no_reverse_hub_dependency` 检查该函数不引用 `_cp`、cp_* 或 controlplane。保留单一 root 定义、唯一 convergence authority、reader_identity 等现有断言；更新 architecture.md 的一句全称描述。

- [ ] **Step 6：运行相关回归。** 在隔离工作区执行，退出码必须为 0；任何跳过/取消不得计为通过：

```bash
PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m pytest -q --tb=short \
  tests/test_evidence_plan.py \
  tests/test_evidence_preflight.py \
  tests/test_cli_evidence_preflight.py \
  tests/test_preflight_drift.py \
  tests/test_launcher_probe.py \
  tests/test_cli.py \
  tests/test_version_consistency.py::test_controlplane_domain_decomposition_harness_root_seam_and_monkeypatch_hub \
  tests/test_version_consistency.py::test_controlplane_cmd_evidence_harness_root_and_collaborator_monkeypatch_parity \
  tests/test_version_consistency.py::test_cli_module_monkeypatch_seams_intercept_parser_and_choices \
  tests/test_version_consistency.py::test_evidence_plan_pilot_has_no_reverse_hub_dependency
python3 -m ruff check src/harness/controlplane.py src/harness/commands/tasks_impact.py \
  tests/test_evidence_plan.py tests/test_version_consistency.py
git diff --check
```

若 ruff 在现有环境不可用，报告阻断，不自动安装。probe 测试只用已有测试夹具，不探测用户提供的真实 launcher。真实 CLI 测试应继续断言受保护元数据字节不变、pending 拒绝与 freshness；只读 Git 查询和既有锁协调不误称“零系统调用”。

- [ ] **Step 7：核对新增代码。** 自审完整试点 diff，尤其回退/异常边界；核对没有第二条命令迁移、共享协议改写、无依据测试删除和新 import 环。报告特征测试、预期 RED、新相关 GREEN、无法取得的独立审查与基线失败，不能复用前次 117 PASS 作为本次验证。

- [ ] **Step 8：停在可审阅交付。** 给出隔离路径、差异、实际命令/结果和限制。没有 commit 授权，因此不执行 git add/commit/push/合并。若要扩展到其他命令，另行确认，不在本任务里推进。

## 自审结论与止损

Spec 的两个分支、公共/直接导入兼容、root/output hook、内部模块替换边界、真实 CLI、局部 AST 护栏及非目标均有对应步骤；五项 Review Focus 对应 Step 2/3/5。没有独立子任务可并行，Native 最合适。

若保持兼容需要抽 task repository、移动共享异常、改下游域协议或增加通用依赖机制，停止重新确认；不要通过删掉相关测试来完成试点。本计划已实施；随后按用户明确要求将同一五文件差异安全应用到主工作区 main，并重新验证166 PASS / 111.12s、Ruff/diff通过。后续直接在 main 工作。最新账本 `.superpowers/sdd/2026-12-19-controlplane-hub-pilot-main/`；隔离树保留原始自审/RED证据作为备份。无提交、合并或独立审查。
