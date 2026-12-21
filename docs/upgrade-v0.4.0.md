# Upgrading from v0.3.2 to the v0.4.0 candidate

**v0.4.0 is not published.** The [v0.3.2 release](https://github.com/yezhwi/superpowers-engineering-harness/releases/tag/v0.3.2) is the pinned installation target. A source build labeled `0.4.0` is not proof of a release. This guide does not authorize migration, cleanup or deployment.

## Before changing writers

1. Confirm macOS, Python 3.11+ and a supported local filesystem. Source builds require `setuptools>=77.0.3`. Do not use the wheel filename alone to infer platform support.
2. Identify CLI, skills, automation and other writers for each worktree. Stop writes before taking a consistent, recoverable backup of the workspace, `.harness`, existing `.harness-store`, retained data and local changes. A copied store does not automatically acquire a new owner.
3. Keep the previous CLI and matching skills available. Verify the candidate CLI with `harness --help` outside the live workspace. Test the upgrade in a disposable repository first. Do not run `harness init` as a migration tool.

## Select only the changes you need

| Area | Upgrade action | Older readers |
|---|---|---|
| Legacy layout | Keep it unbound unless you explicitly choose migration. Installing software is not an apply operation. | Do not assume mixed-version writers are safe. |
| Stable storage | Follow [inspection, planning and maintenance](stable-storage.md). Require `harness-storage-layout/v1` in all participating writers and explicit approval for the exact plan. | A v0.3.2 Gate reader rejects the new layout marker. Never remove it to bypass admission. |
| Context | Projection changes from 5 to 6. Regenerate stale derived data with `harness context` for eligible tasks. | Do not edit hashes or treat prior Context as current proof. |
| Test scope | Leave `minimum_reader: 0.3.2` unchanged. For missing provenance, follow [test-scope migration](test-scope-migration.md). | MIGRATE reconstructs provenance only; it cannot retire or rebind obligations. |
| Plans and Findings | Keep valid Plan v2 records. Plan v3, batch closure and proof maintenance introduce new persisted structures. Confirm compatible readers before writing them. | A v0.3.2 schema cannot validate a v3 journal or batch closure. Do not rewrite these records as legacy data. |

## Rollback

- **Before new writes:** stop the candidate and restore the previous CLI and matching skills together. Verify the selected launcher and version before resuming work.
- **After new writes or interrupted migration:** stop all writers, preserve the current state and inspect pending operations using a compatible reader. Use the [documented recovery procedure](stable-storage.md#failure-and-explicit-recovery) for interrupted storage operations. Recovery is not a downgrade.
- **If older tooling cannot read the state:** keep a compatible reader. A coordinated restore requires separate authorization, verified ownership and a plan to preserve post-backup work. Do not delete journals, evidence, audit events, layout markers or retained slots to force rollback.

## 中文速查

v0.4.0 尚未发布。升级前核对 macOS、Python 3.11+、工作区和所有写入端，暂停写入并备份。安装不会自动切换存储；旧项目可保留原布局和 Plan v2。Context 投影由 5 变为 6，旧快照失效时重新生成，不改测试范围最低读取版本。

写入新版存储、Plan v3 或批量闭环前，先确认所有读取端兼容。尚未写入新数据时，可一起切回旧 CLI 和配套技能；若已写入或迁移中断，请先停止写入、保留现场并使用兼容工具检查。不要通过删除标记、证明或历史记录强行回退。
