# Harness Architecture: Big Picture

Superpowers Engineering Harness is deterministic control plane around agent development work. Agents and skills make engineering judgments. Harness persists artifacts, validates relations, controls state transitions, and blocks unsupported completion claims.

```text
User requirement
      │
      ▼
Task Contract
Requirements + Invariants + Risk + Test Plan + Observability
      │
      ▼
State machine
CREATED → CLASSIFIED → SPECIFYING → PLANNED → IMPLEMENTING
                                      │              │
                                      │              └─ TDD / Finding lifecycle
                                      ▼
VERIFYING → REVIEWING → GATING → CONVERGED → DONE
     │            │          │
     │            │          └─ Gate: evidence + freshness + findings + Contracts
     │            └─ complexity / diagnosability / code review
     └─ deterministic test and build proof
```

## Control-plane boundary

```text
Agent / skill
  - interpret requirement
  - inspect source
  - propose Contract, review, Finding, test, fix
  - run approved commands

Harness
  - persist canonical artifacts
  - validate schema and cross-artifact semantics
  - stage/publish review artifacts
  - enforce legal state transitions
  - calculate product evidence freshness separately from control-plane integrity
  - fail-close Gate
```

Harness does not replace code review, business judgment, logging framework choice, or source-code implementation.

## Canonical artifacts

```text
.harness/
├── current-task.yaml       task, state, risk, authorizations, Git baseline
├── requirements.yaml       acceptance requirements and test bindings
├── invariants.yaml         non-negotiable properties and test bindings
├── observability.yaml      Q2/Q3 diagnosability Contract
├── findings/               one Finding per canonical YAML artifact
├── evidence/               command proof, review proof, freshness identity
├── gate.yaml               Gate projection
└── .staging/               uncommitted multi-artifact publish sets
```

Artifacts are source of truth. Status is projection, not separate truth.

## v0.2.7 ownership and convergence

`scope.owned_paths` defines review/verification ownership. `scope.protected_user_paths` remains part of product workspace freshness, but never enters task review scope without explicit adoption.

Product test/build evidence uses the product workspace fingerprint (code, tests, dependencies, non-control-plane config). `.harness/` task state, evidence files, review outcomes, and requirement/invariant verification metadata use a separate control-plane fingerprint and do not stale product proof. Covered tests canonicalize to repository-root paths so subproject cwd selectors bind to test-plan paths.

Diagnosability reviewers publish proposals, not persistent findings. Harness validates, deduplicates, allocates `FND-NNN`, and atomically writes finding plus review evidence mapping. A FIXED finding returns to REVIEWING only through `harness finding resume-review`.

Evidence references resolve ID, filename, canonical relative path, or canonical absolute path. `evidence run` executes commands; `evidence attach` imports complete external provenance without command execution.

Gate assessment separates `quality` from `release_readiness`. A quality PASS is MR-ready only when readiness is READY; DRAFT_ONLY never emits Ready MR output.

### Evidence transport and reference limits

Local command stdout and stderr are drained together; each log retains the last 4,000 characters, replacing malformed UTF-8. Container execution passes the reporter via `kubectl exec` stdin with TTY disabled, using argv rather than a shell. Before importing pytest, the reporter reserves a separate descriptor for the UTF-8 JSON report and sends ordinary stdout (including subprocess output) to the null device. This does not cover interpreter startup before the reporter runs. The host retains at most 16 MiB plus one overflow byte and rejects oversized reports rather than validating a truncated prefix. Container stderr remains diagnostic text. Timeout and cancellation still stop the owned process group.

For a local file with an ID fragment, Context checks the digest and parses the ID from the same observed bytes. It does not cache these bytes across lookups or skip the independent scope-exit and publication checks.

For local ID fragments, a changed digest takes precedence over malformed UTF-8 (`CONTEXT_STALE` vs `CONTEXT_REFERENCE_BROKEN`). When resolving a local or archived YAML ID fragment, Context traverses `!!pairs` and `!!omap` entries and counts alias occurrences separately. An ancestor cycle, more than 128 levels below the root, or more than 100,000 visited values per lookup is `CONTEXT_REFERENCE_BROKEN`. These are traversal limits, not a bound on parsing arbitrary YAML.

The macOS CI workflow runs core checks and targeted regressions on pushes to main and pull requests. Maintainers can request a separate repository regression via **Actions → CI → Run workflow**. It does not produce task evidence or change the related-only policy.

## Core proof loops

```text
Requirement → executable test binding → fresh Evidence → Gate

Review failure → Finding → reproduce RED → fix GREEN → verify → Gate

Already on the reference branch → GREEN evidence → verify-existing
                               → ordinary bugfix still RED → GREEN

Diagnosability Contract → scope-bound review → DIAG Finding when failed
                       → static-compliance closure → Gate
```

A test that is not bound to Requirement/Invariant is useful regression coverage, but does not prove a Contract item. Evidence that is stale, mismatched, or missing required coverage does not satisfy Gate.

## Risk routing

```text
Q0  answer only; no Harness task
Q1  FAST: RED / fix / GREEN / Light Gate; already-implemented work may use
    verify-existing (valid persisted record + GREEN, no forged RED) from CLASSIFIED or PLANNED;
    requires_reproduction leaves CLASSIFIED for normal finding/reproduce workflow
Q2  STANDARD: Task Contract, verification, review, Gate
Q3  STRICT: Q2 plus mandatory non-sentinel Observability Contract and fresh diagnosability review
```

Risk can escalate but never downgrade. User authorization controls Harness actions such as commit, push, and release; it does not prove external actions did not occur. Harness never executes a full-suite test command: only impact-related verification is allowed, even when AGENTS.md requests otherwise. Related test evidence is append-only by command and covered-test identity; Gate unions fresh coverage records. `VERIFYING → REVIEWING` performs Gate freshness preflight, and STANDARD/STRICT plans reject missing declared test target files before implementation.

## Diagnosability review integrity

```text
Review input
      │
      ▼
input validation
      │
      ▼
readiness validation
Contract + Findings + Scope + Git HEAD + product workspace fingerprint
      │
      ▼
.harness/.staging/<operation-id>/
      │
      ▼
publish canonical Findings + review evidence
      │
      ▼
Gate / Finding closure
```

Failed checks require linked, in-scope DIAG Findings. Contract mismatch, unsupported `not_applicable`, stale review identity, and invalid Finding linkage fail closed. A review with failed checks routes to DEFECT; it cannot make Gate pass.

## Opt-in stable storage boundary

[Stable storage guide](stable-storage.md) describes the development candidate,
not permission to activate existing data. Valid `harness-storage-layout/v1`
ownership binds canonical `.harness` and a worktree-local `.harness-store`.
Ordinary regular-file publication and cross-root directory coordination remain
separate protocols sharing one workspace owner. Unknown/pending coordination
blocks ordinary facts even when the current root is absent.

The directory journal owns typed actions, inode acknowledgements, commit/abort
and explicit recovery. Archive resolution owns explicit source origins,
selected-entry freshness, exact members and persistent ID reservations.
Migration compiles ACTIVATE/M1/M2 plans and checks the exact selected user grant
and maintenance declaration. Bound task replacement compiles a fresh candidate,
a single qualified archive and flat old-root retention; it never copies history
or prior retention into the next task. Experiment classification has no write or
GC authority. A terminal receipt is a storage fact, not task completion.

Compatible/stopped writer maintenance remains an operator assumption; advisory
locks do not sandbox arbitrary old tools or held file descriptors. Unknown old
fixtures stay opaque, raw historical command paths are not rewritten, and
read-only previews do not imply global dependency closure or physical savings.
Store-backed destructive prune/GC requires a later separate design and grant.

## Internal package layering (`src/harness/`)

Runtime modules follow a strict acyclic layering with explicit seams, macOS (`darwin`) native filesystem primitives, and zero direct I/O inside `context/`:

```text
Layer 0 (stdlib-only foundations, zero upward harness.* imports)
  ├── errors.py              shared domain exception hierarchy
  └── diagnostics.py         opt-in HARNESS_DEBUG=1 single-line ASCII JSONL stderr channel

Layer 1 (POSIX / Darwin storage & publication primitives)
  ├── publication_fs.py      macOS-only renameatx_np exchange/no-replace & capability probes
  ├── publication_core.py    shared dir_fd, O_NOFOLLOW, fsync, and atomic-write primitives
  ├── source_access.py       bounded no-follow regular-file snapshot reads
  ├── transaction.py         multi-artifact staging, publication, and recovery protocol
  ├── task_replacement.py    atomic legacy task replacement with flat depth-1 retention hoisting
  ├── retention_prune.py     two-phase plan-bound `harness retention prune` cleanup (dir_fd + O_NOFOLLOW)
  └── storage/               journal (DirectoryOperation.load_state), archive, migration (require_migration_plan), turnover

Layer 2 (deterministic domain engines & isolated Context closure)
  ├── state_machine.py       legal transition graph
  ├── quality_gate.py        modular Gate evaluators & preflight checks
  ├── alignment.py           contract hash & sealed freeze drift detection
  ├── context/               FileContextSource, read_scope, integrity (load_stable_context, project_context), store (context_paths), escalation
  └── evidence_validator.py  product/control-plane freshness & pytest execution qualification

Layer 3 (CLI & control-plane command routing)
  ├── cli_parser.py          standalone argparse & legacy argv normalization
  ├── cli.py                 lazy-loaded command dispatch, resilient CWD restore, exit codes
  ├── controlplane.py        convergence authority, harness_root() seam, and dynamic monkeypatch hub
  └── src/harness/commands/  8 domain command modules (tasks_impact, alignment_contracts,
                             lifecycle_transitions, plan_architecture, reviews_evidence,
                             findings_contracts, _common, __init__)
```

`tests/dependency_closure.py` checks reviewed Context dependencies and direct I/O during testing. It is not shipped in the wheel. Runtime read restrictions remain in `context/read_scope.py` and `source_access.py`.

Most control-plane command handlers under `src/harness/commands/` resolve `.harness` through `controlplane.harness_root()` and look up shared collaborators dynamically via `controlplane`. Commands call functions defined in their own module directly, except for three compatibility hooks: `_cmd_task_classify_locked`, `_cmd_task_escalate_locked`, and `_verify_record`. Re-exports remain callable, but replacing them on `controlplane` does not intercept direct calls. The lifecycle guards consume `architecture_freeze_facts` from `commands.alignment_contracts` and use the returned mode for legacy bootstrap. Each check resolves the mode once.

`task new` and `task recover` enforce separate state and reason checks before sharing the replacement path. Only recovery writes `recovery.yaml` in legacy archives. Bound stores use their own turnover protocol, never legacy copying on failure.

The public `controlplane.cmd_evidence_plan` facade passes root and output hooks explicitly so the command resolves them inside its own error handling. That implementation defaults to the shared root name and built-in output when called directly; it no longer reads overrides from `controlplane`, including replacement collaborator module objects.

## Release boundary

```text
Feature complete
→ focused verification
→ review / Gate PASS
→ version + changelog
→ impact-related verification only
→ package checks
→ commit + push
→ immutable annotated tag
→ GitHub Release
```

Never move published tags. A fix after release becomes next patch release.
