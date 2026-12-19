# Sculptor — Requirements

This document specifies the product's measurable targets, limits, compatibility bars, data and
integration contracts, and cross-cutting guarantees as they exist today.

## How to read this document

This is the requirements leg of the specification set. `SPEC.md` describes *what the product is and
how each feature behaves*; this document pins the **measurable and contractual** facts that prose
deliberately leaves out — numeric targets, version/platform bars, persistence and migration
guarantees, integration contracts, and where the product is intentionally configurable or currently
unspecified.

| Document | Answers | Layer |
|---|---|---|
| `SPEC.md` | *What is the product, and how does each feature behave?* | Functional behavior, in prose |
| `scenarios.md` | *What exactly happens on screen, action by action?* (Given/When/Then) | UI-level acceptance |
| `scenario_coverage.md` | *Which test demonstrates each scenario?* | Coverage / traceability to tests |
| **`requirements.md`** (this doc) | *What measurable targets, limits, and contracts does the product meet?* | Requirements |

**This document does not restate functional behavior.** Where a requirement is "behave as described,"
it points at the spec section and scenario area rather than re-deriving the behavior (which would
duplicate and drift). What it adds is everything the descriptive spec intentionally omits.

### Conventions

- **Requirement IDs** are stable (`REQ-<AREA>-NNN`) so tests, tickets, and reviews can cite them.
  Areas: `FUNC` (functional), `NFR` (non-functional, measurable), `COMPAT` (platform/deps),
  `DATA` (persistence/migration), `INT` (external integrations), `SEC` (security/privacy/telemetry).
- **RFC 2119 keywords**, scoped to the product: **MUST** = a guarantee the product always upholds;
  **SHOULD** = the product's default/expected behavior, with deliberate or configurable exceptions;
  **MAY** = optional or user-configurable.
- **Criticality** — how central a capability is to the product: **Core**, **Standard**, **Optional**,
  **Experimental**. (Experimental capabilities are opt-in; see `SPEC.md` §7.12.)
- **Source values** are quoted from the current implementation with repo-relative `path:line`
  citations, so each number in this doc is verifiable. A requirement tagged **[Unspecified]** is one
  the product does **not** currently pin down — these are real gaps in the specification, collected in
  §7 (Open questions).
- Citations use repo-relative paths; line numbers are as of this writing and may drift — treat the
  symbol/constant name as the durable reference.

---

## 1. Functional requirements

The functional behavior lives in `SPEC.md` §7–§8 and is verified, action-by-action, by `scenarios.md`.
Rather than copy it, this section indexes the product's capabilities with a criticality rating and
pointers to their spec/scenario home.

| ID | Capability | Spec | Scenarios | Criticality |
|---|---|---|---|---|
| REQ-FUNC-001 | Onboarding & connecting a repo (wizard, dependency checks, repo add/init) | §7.1 | `ONB`, `ADDREPO` | Core |
| REQ-FUNC-002 | Workspaces: create (worktree default), banner, setup command, lifecycle, delete | §7.2 | `ADDWS`, `WS` | Core |
| REQ-FUNC-003 | Rich chat agent loop: compose/send, streaming, tools, status, steer (stop/queue/interrupt), questions, footer, errors | §7.3.1 | `CHAT`, `MSG` | Core |
| REQ-FUNC-004 | `/btw` read-only side question | §7.3.1 | `CHAT` | Optional |
| REQ-FUNC-005 | Terminal agents (plain Terminal + registered, e.g. "Claude CLI") | §7.3.2 | `WS`, `CHAT` | Standard |
| REQ-FUNC-006 | Multiple agents per workspace: tabs, status dots, create/rename/reorder/delete, peek, subagents, background tasks | §7.4 | `WS`, `CHAT` | Core |
| REQ-FUNC-007 | Changes: Browse/Changes/Commits, diff view, scope picker, discard, commit | §7.5 | `PANEL` | Core |
| REQ-FUNC-008 | Pull/Merge requests: create, status dots, detail dropdown, retarget, CI babysitter toggle | §7.6 | `WS` | Core |
| REQ-FUNC-009 | Built-in workspace terminal(s) | §7.7 | `PANEL` | Standard |
| REQ-FUNC-010 | Skills & workflows: picker, library panel, `sculptor-workflow` pipeline, `fix-bug`, `setup-repo` | §7.8 | `SKILL`, `CMDP` | Standard |
| REQ-FUNC-011 | Command palette & navigation: tabs, Cmd+K / Cmd+P, bottom bar, focus/zen mode, version popover | §7.9 | `SHELL`, `CMDP`, `HELP` | Core |
| REQ-FUNC-012 | Settings (all sections) | §7.10 | `SET` | Core |
| REQ-FUNC-013 | Actions & notes; mentions & path autocomplete | §7.11 | `ACT`, `MENT` | Optional |
| REQ-FUNC-014 | Experimental surface (toggles, experimental skills/panels, container backend) | §7.12 | `SET`, `PANEL` | Experimental |
| REQ-FUNC-016 | Extensions: on-by-default extension system, Extensions settings section with a global enable/disable toggle, bundled Linear extension enabled by default | §7.13 | `PANEL`, `SET` | Standard |
| REQ-FUNC-017 | jj (Jujutsu) workspaces: Jujutsu settings section, per-repository colocation and use-jj switches, jj workspace creation, bookmark pill, Revisions panel, stale working copies | §7.14 | `ADDWS`, `WS`, `PANEL`, `SET` | Optional |
| REQ-FUNC-015 | `sculpt` CLI: full command surface, `--json`, env-var defaults, cross-surface visibility | §8 | (CLI-level, see §5.4) | Standard |

- **REQ-FUNC-100 (MUST).** Every behavior enumerated in `scenarios.md` is a product requirement; that
  corpus — not the table above — is the exhaustive functional contract, and `scenario_coverage.md`
  measures how well each behavior is demonstrated by an automated test. The table only rates
  criticality.
- **REQ-FUNC-101 (MUST).** **Cross-surface consistency.** A Workspace or Agent created via `sculpt`
  MUST appear in the GUI, and vice versa, because both surfaces are clients of one local backend over
  one persisted store (`SPEC.md` §5, §8). _This is `SPEC.md` Open Issue #3 — it has no §9 guarantee
  there today; this requirement is its home._
- **REQ-FUNC-102 (SHOULD).** Feature gating: every capability marked experimental in `SPEC.md` §7.12
  is opt-in and off by default, **except** Smooth streaming, which is on by default (`SPEC.md` §7.12).

---

## 2. Non-functional requirements (measurable)

`SPEC.md` §9 states the cross-cutting guarantees qualitatively ("the UI stays live," "durable,"
"make progress in parallel"). This section attaches the **measurable bars** the product holds to,
and flags the targets it does not currently define.

### 2.1 Responsiveness & live updates (→ SPEC §9.4)

- **REQ-NFR-001 (MUST).** Agent output, status changes, and file-change indicators appear in the UI
  without manual refresh, driven by the live update stream (full snapshot on connect, then deltas).
- **REQ-NFR-002 (SHOULD).** Default in-flight request timeout is **10 s**
  (`sculptor/frontend/src/common/state/requestTracking.ts`); a request exceeding it surfaces an error
  rather than hanging.
- **REQ-NFR-003 (SHOULD).** UI debounce/throttle budgets that shape perceived responsiveness:
  - agent status: **500 ms** (`.../chat-alpha/useAgentStatus.ts`)
  - auto-scroll / jump-to-bottom / in-file search: **150 ms** (`.../chat-alpha/hooks/`, `diffPanel/useInFileSearch.ts`)
  - active-prompt scroll throttle: **100 ms**; mark-read: **1000 ms**; panel-layout sync: **2000 ms**
  - branch-name preview: **250 ms**; branch-name collision check: **300 ms** (`components/newWorkspace/hooks/useBranchNamePreview.ts`)
- **REQ-NFR-004 [Unspecified].** The product defines no explicit end-to-end **streaming latency**
  budget (model token emitted → rendered) or **interaction latency** (click → visible response) target.
  → OPEN-1 (§7).

### 2.2 Concurrency & scale (→ SPEC §9.2)

- **REQ-NFR-010 (MUST).** Many agents across many workspaces run concurrently and make independent
  progress. Agents in the **same** workspace share files with **no locking** — this is documented,
  accepted behavior, not a defect (`SPEC.md` §9.2, §7.4).
- **REQ-NFR-011 (SHOULD).** PR/CI status polling runs a bounded worker pool of **4** with a global
  minimum spacing of **1.5 s** between provider API calls across workers, so polling cannot stampede a
  provider (`sculptor/sculptor/web/pr_polling_service.py`).
- **REQ-NFR-012 [Unspecified].** The product enforces **no cap** on max concurrent agents, max
  workspaces, or subagent fan-out (searched; none found). Whether these should be bounded — and the
  resource model that makes "uncapped" safe — is undefined. → OPEN-2 (§7).

### 2.3 Crash recovery & resumption (→ SPEC §9.3)

- **REQ-NFR-020 (MUST).** Quit/crash + reopen restores all workspaces, agents, and full conversation
  history. A running agent is reattached/resumed where possible; an unanswered question asked before
  the interruption remains answerable after reopen.
- **REQ-NFR-021 (MUST).** Failures surface visibly (never silent); an errored agent SHOULD offer a
  restore/continue path unless its workspace was deleted.
- **REQ-NFR-022 (SHOULD).** Resumption uses the agent CLI's own session continuation (Claude
  `--resume <session_id>`; Pi `--session-dir`+`--session-id`) and tolerates a **corrupt session tail**
  by resuming from the valid prefix
  (`sculptor/sculptor/agents/default/claude_code_sdk/process_manager_utils.py`). See REQ-INT-021.

### 2.4 Persistence & durability (→ SPEC §9.5)

- **REQ-NFR-030 (MUST).** Workspaces, agents, full conversation history, and settings persist locally
  and survive both restart and in-place upgrade to a newer app version. (Detailed data requirements:
  §4.)
- **REQ-NFR-031 (SHOULD).** The local DB runs in **WAL** journal mode with a **15 s** busy timeout to
  tolerate concurrent access (`sculptor/sculptor/database/core.py`).

### 2.5 Custom/remote backend timing (→ SPEC §7.12, §9.1)

- **REQ-NFR-040 (SHOULD).** Backend-readiness timeout (app waits for the launcher's printed URL):
  **20 s** production, **10 s** dev, **60 s** testing (`sculptor/frontend/src/electron/main.ts`). The
  app auto-restarts a crashed custom backend with backoff.
- **REQ-NFR-041 [Unspecified].** The custom-backend restart **backoff schedule** (base, factor, cap,
  max attempts) is delegated to the retry library and not pinned in product config. → OPEN-3 (§7).

### 2.6 Diff & input limits

- **REQ-NFR-050 (SHOULD).** A diff over **500 lines** is gated behind "Show full diff"
  (`.../diffPanel/LargeDiffGate.tsx`). Binary files and renames/deletes show an explanatory banner
  instead of a diff (`SPEC.md` §7.5).
- **REQ-NFR-051 (SHOULD).** Max single file/image upload is **20 MB**
  (`sculptor/frontend/src/components/FileUploadUtils.ts`). Outside the desktop app (web / OpenHost),
  attachment uploads and previews are routed **through the backend over HTTP** rather than a desktop
  IPC handler, so image attachment works in web mode too; an HTTP-uploaded attachment is cleaned up
  when its task is deleted (`sculptor/sculptor/agents/attachments.py`).
- **REQ-NFR-052 [Unspecified].** Max **attachment count** per message is not enforced. → OPEN-4 (§7).
- **REQ-NFR-054 (SHOULD).** In a **jj workspace**, jj snapshots a new file only up to **10 MiB** by
  default (jj's own default is 1 MiB); larger new files stay untracked and never reach the diff. The
  limit is user-configurable in Settings → Jujutsu, which accepts **1 to 1024 MiB**
  (`MIN_SNAPSHOT_SIZE_MIB` / `MAX_SNAPSHOT_SIZE_MIB`,
  `sculptor/frontend/src/pages/settings/components/JjSettingsSection.tsx`); the stored setting itself
  only has to be at least 1 (`jj_snapshot_max_new_file_size_mib`, `ge=1`,
  `sculptor/sculptor/config/user_config.py`; `SPEC.md` §7.14).
- **REQ-NFR-053 (MAY).** Default file-browser split ratio is **50/50**; split-vs-unified, wrapping,
  and tab-close behavior are user-configurable (`sculptor/sculptor/config/user_config.py`; `SPEC.md` §7.10).

### 2.7 Polling & freshness defaults

- **REQ-NFR-060 (SHOULD).** PR/CI status polling defaults: interval **30 s**, floor **10 s**;
  closed-workspace multiplier **6×**; merged/closed (terminal) multiplier **10×**; not-ready retry
  **30 s**; provider rate-limit cooldown **60 s** (`sculptor/sculptor/config/user_config.py`,
  `sculptor/sculptor/web/pr_polling_service.py`). Interval and multiplier are user-configurable (`SPEC.md` §7.10).
- **REQ-NFR-061 (SHOULD).** Local workspace/remote-branch polling interval is **3 s**
  (`sculptor/sculptor/web/repo_polling_manager.py`); git-info lookups time out at **10 s**, branch-name preview
  git calls at **5 s**.
- **REQ-NFR-062 (SHOULD).** CI babysitter defaults: **off**, retry cap **3**
  (`sculptor/sculptor/config/user_config.py`).

### 2.8 Agent defaults

- **REQ-NFR-070 (MUST).** New-agent defaults: model = the user's **configured Settings default** if
  set, else the **most-recently-used** model (recorded whenever the user switches model in chat;
  `lastUsedModelAtom`, `sculptor/frontend/src/common/state/atoms/userConfig.ts`), else a hardcoded
  fallback of **`CLAUDE_5_5_OPUS` ("Opus 5.5")**, the newest pinned Opus (Fable, though listed in
  the switcher, is not the default). Effort = **Extra High (`xhigh`)**, fast mode
  = **off** (`sculptor/sculptor/config/user_config.py`, `sculptor/sculptor/web/derived.py`). All three
  are user-overridable in Settings → Agent (`SPEC.md` §7.10). **Fast mode** is offered only on models
  that support it — Opus 5.5, Opus 5, and Fable 5.2; Opus 4.8 is excluded because its upstream fast mode is
  deprecated — and is disabled for the rest (`sculptor/frontend/src/common/utils/modelCapabilities.ts`).
  The backend applies the same rule when it launches a turn, whatever sent it
  (`FAST_MODE_MODELS`, `sculptor/sculptor/agents/default/constants.py`).

---

## 3. Platform & dependency compatibility (→ SPEC §11)

`SPEC.md` §11 names the OS targets; this section pins the versions the product builds, runs, and
depends on.

### 3.1 Build & runtime platforms

- **REQ-COMPAT-001 (MUST).** Sculptor ships a **macOS (Apple Silicon / arm64)** build. macOS x64 is
  **not** a target (CI builds arm64 only; the managed Claude binary has no darwin-x64) —
  `.github/workflows/build-desktop.yml`, `sculptor/sculptor/services/managed_tools.py`.
- **REQ-COMPAT-002 (SHOULD).** Sculptor ships a **Linux x64** build; **Linux arm64** is best-effort /
  non-blocking (`.github/workflows/build-desktop.yml`; `SPEC.md` §11.1).
- **REQ-COMPAT-003 [Unspecified].** The supported **minimum macOS version** is not stated as a
  product requirement (CI builds/tests on macOS 14 Sonoma; Electron 45's own floor is macOS 13 Ventura), and
  the **minimum Linux glibc** is likewise unpinned. → OPEN-5 (§7).

### 3.2 Toolchain / framework baselines

The product is built against the following baselines (informational; relevant to anyone building or
packaging Sculptor):

| Component | Pinned value | Source |
|---|---|---|
| REQ-COMPAT-010 Python | **>=3.14, <3.15** (pinned 3.14) | `pyproject.toml`, `.python-version` |
| REQ-COMPAT-011 Node.js | **24.17.0** | `sculptor/frontend/.nvmrc` |
| REQ-COMPAT-012 Electron | **45.0.0** (Forge **7.11.2**) | `sculptor/frontend/package.json` |
| REQ-COMPAT-013 uv (Python pkg mgr) | **>=0.11.22** | `pyproject.toml` |
| REQ-COMPAT-014 TypeScript / React / Jotai / Radix Themes / Vite | **6.0 / 19.2 / 2.20 / 3.3 / 6.4** | `sculptor/frontend/package.json` |

### 3.3 Required external binaries

- **REQ-COMPAT-020 (MUST).** **Claude CLI** is required. Compatibility window: **recommended 2.1.339,
  minimum 2.1.339, maximum 2.99.99, blocked 2.1.101**; supported platforms **darwin-arm64** and
  **linux-x64** (`sculptor/sculptor/services/managed_tools.py`). Sculptor can install/manage it and can use a
  user-supplied binary (`SPEC.md` §7.1, §7.10).
- **REQ-COMPAT-021 [Unspecified].** **Git** is required and is **runtime-detected with no
  minimum-version check** (searched; none found). The minimum supported git version is undefined
  (worktree support is the relevant capability). → OPEN-6 (§7). The git that jj runs for a jj
  workspace is the one exception, with a floor of its own (REQ-COMPAT-024).
- **REQ-COMPAT-022 (SHOULD).** The **Pi** harness pins **1.10.0**; platforms
  darwin-arm64, darwin-x64, linux-x64, with per-platform sha256 checksums
  (`sculptor/sculptor/services/managed_tools.py`). A version mismatch fails clearly (REQ-INT-022).
- **REQ-COMPAT-023 (MUST, conditional).** The PR surface requires **`gh`** (GitHub CLI) present and
  authenticated; absence/non-auth degrades to a documented error state, never a crash (§5.1,
  `SPEC.md` §7.6). `gh` is also the optional credential used for in-app GitHub repo cloning and the
  onboarding GitHub sign-in (REQ-INT-004; `SPEC.md` §7.1) — optional, not required to launch Sculptor.
- **REQ-COMPAT-024 (SHOULD).** **jj (Jujutsu)** is **optional** and needed only by repositories that
  use jj workspaces. Sculptor pins **0.47.1** for its managed copy and accepts any jj from **0.47.1 up
  to 0.999.999** (that release or any later 0.x; a 1.x jj is refused); the managed copy ships for
  **darwin-arm64, darwin-x64, linux-x64 and linux-arm64**, each with a sha256 checksum
  (`JJ_PINNED_VERSION`, `sculptor/sculptor/services/jj_version.py`; `JJ_VERSION_RANGE`,
  `sculptor/sculptor/services/managed_tools.py`). The managed copy is first downloaded **only on an
  explicit user action**, never at startup (`installs_on_startup_when_missing = False`); once a managed
  copy exists, startup replaces it when it is broken or out of range (`_auto_install_if_needed`,
  `sculptor/sculptor/services/dependency_management_service.py`). jj counts as usable
  only when it is installed, runs, is in that range, runs a git of at least **2.42.0** — the oldest the
  pinned jj accepts, from its `git.executable-path` or else `PATH` (`JJ_MINIMUM_GIT_VERSION`,
  `sculptor/sculptor/services/jj_version.py`) — and has an **author identity** (`user.name` and
  `user.email`); and, when it is otherwise usable, any different jj the user's login shell runs must
  also be in that range, since it shares the colocated repository. The readiness check reports the
  first of those that fails, in that order
  (`_jj_readiness_from_check`, then `_with_login_shell_jj` for the login shell's jj,
  `sculptor/sculptor/services/dependency_management_service.py`), and
  `sculptor/sculptor/services/jj_availability.py` words it for the user (`SPEC.md` §7.14).

---

## 4. Data persistence, durability & migration (→ SPEC §9.5, §10.9)

`SPEC.md` quarantines SQLite/Alembic as implementation. They are first-class here because the product
makes durability and upgrade-survival guarantees (§9.5) that rest directly on this layer.

### 4.1 On-disk layout & store

- **REQ-DATA-001 (MUST).** User data lives in a single **Sculptor folder**, resolved from **build
  context** in strict precedence (`get_sculptor_folder()`, `sculptor/sculptor/utils/build.py`): (1) the
  **`SCULPTOR_FOLDER` env var**, if set, wins outright; else (2) **running from source** — detected by
  walking parents for a `.git` or `.jj` directory — uses `<repo>/.dev_sculptor` (or `~/.dev-sculptor` if no repo
  root is found); else (3) a **packaged dev build** — detected by a `.dev` version suffix — uses
  `~/.dev-sculptor`; else (4) a **packaged production build** uses `~/.sculptor`. "Packaged" means a
  PyInstaller bundle (`hasattr(sys, "frozen")`), mirrored on the Electron side as `app.isPackaged`. The
  workspaces sub-path is separately overridable via `SCULPTOR_WORKSPACES_FOLDER`. The Electron shell
  resolves the same folder independently and **must stay consistent** with the backend
  (`sculptor/frontend/src/electron/logger.ts` `getSculptorFolder`).
- **REQ-DATA-002 (MUST).** Within it: `internal/database.db` (SQLite), `internal/config.toml`
  (settings), `internal/logs/`, `internal/uploads/`, `internal/artifacts/`, `internal/jj-bin/` (a single
  `jj` symlink to the jj Sculptor resolved, put first on `PATH` for processes in jj workspaces;
  `get_jj_bin_dir`, `sculptor/sculptor/utils/build.py`), `workspaces/`, and a
  top-level `.format_version` marker (`sculptor/sculptor/utils/build.py`, `sculptor/sculptor/utils/migration.py`).
- **REQ-DATA-003 (MUST).** The store keeps an **append-only immutable snapshot table per entity plus a
  materialized `<entity>_latest` view maintained by DB triggers**; the immutable log is the source of
  truth (`sculptor/sculptor/database/core.py`, `automanaged.py`). The externally-observable guarantee is that
  full history is retained and current state is cheap to read.
- **REQ-DATA-004 (MUST).** Persisted entities: **UserSettings, Project, Workspace, Task,
  SavedAgentMessage, Notification** (`sculptor/sculptor/database/models.py`). _("Task" is the vestigial internal
  primitive backing an Agent — see `SPEC.md` §6; it is a storage concern, not a product concept.)_
- **REQ-DATA-005 (MUST).** The `SCULPTOR_FOLDER` override is the **test/dev isolation lever** the test
  substrate rests on (→ `SPEC.md` §10.8): every integration-test backend is launched with
  `SCULPTOR_FOLDER` pointed at a throwaway temp dir (`get_testing_environment`,
  `sculptor/sculptor/testing/server_utils.py`), so tests never read or mutate a developer's real
  `~/.sculptor`/`~/.dev-sculptor` and can run reproducibly in parallel; the `custom_sculptor_folder`
  pytest marker (`SPEC.md` §10.3) tags tests that require their own folder. Because
  `get_sculptor_folder()` is process-cached (`functools.cache`), tests that vary the env must clear the
  cache (`get_sculptor_folder.cache_clear()`).

### 4.2 Durability & upgrade survival

- **REQ-DATA-010 (MUST).** Settings, the database (projects/workspaces/agent history/messages),
  workspace directories, logs, and uploads survive an in-place app upgrade (covered by
  `test_migration.py`; `SPEC.md` §9.5).
- **REQ-DATA-011 (MUST).** Alembic migrations run automatically at startup, upgrading the DB to head;
  a detected **downgrade** (DB newer than app) fails with a clear, actionable error rather than
  corrupting data (`sculptor/sculptor/database/core.py`). Migrations are **forward-only** in practice
  (downgrade stubs are mostly no-ops).
- **REQ-DATA-012 (MUST).** Every Alembic migration ships a **companion version test** under
  `sculptor/sculptor/database/alembic/version_tests/` (seed → migrate → verify), enforced by
  `test_every_migration_has_a_test_fixture()` (`sculptor/sculptor/database/README.md`) — the process guarantee
  that lets the schema evolve safely.
- **REQ-DATA-014 (SHOULD).** The **CI babysitter pause** choice is stored per workspace
  (`Workspace.ci_babysitter_paused`) and **survives an app restart** — a paused babysitter stays paused
  on relaunch rather than silently resuming (`sculptor/sculptor/services/ci_babysitter_service/coordinator.py`;
  `SPEC.md` §7.6).
- **REQ-DATA-015 (MUST).** A project's **`use_jj_for_new_workspaces`** flag is persisted on the
  `project` row, added by migration `66b62ccf5ff4` with a default of **off**, so every existing
  repository keeps creating git worktrees after the upgrade (`sculptor/sculptor/database/models.py`).
  A workspace's kind (git worktree or jj workspace) is fixed when it is created; changing the flag
  later affects only new workspaces (`SPEC.md` §7.14).
- **REQ-DATA-013 (MUST).** Versioned JSON columns (e.g. `Task.task_inputs`, `SavedAgentMessage.message`,
  which store unions of agent-message/input variants) are guarded by a **frozen Pydantic-schema
  snapshot** (`alembic/frozen_pydantic_schemas.json`); a model change that isn't reflected fails a test
  until a migration is authored or the change is confirmed back-compatible (`alembic/json_migrations.py`).

### 4.3 Backward compatibility & folder migration

- **REQ-DATA-020 [Unspecified].** The product does not state a **back-compat horizon** — how far back
  older data folders / DB versions are guaranteed readable. → OPEN-7 (§7).
- **REQ-DATA-021 [Unspecified].** There is **no automated relocation** of a legacy data folder. A
  user on an old layout (e.g. `~/.sculptor_data`) is **not** auto-migrated to `~/.sculptor`; only the
  fresh-folder bootstrap (REQ-DATA-022) runs at startup. This sharpens the open back-compat question
  (REQ-DATA-020 → OPEN-7): a user with pre-existing data on an older layout has no built-in upgrade
  path.
- **REQ-DATA-022 (SHOULD).** Startup tolerates an old/unversioned folder by bootstrapping the
  structure and writing `.format_version` (`sculptor/sculptor/utils/migration.py`); config loading tolerates
  legacy fields via model validators (e.g. old `claude_binary_mode` folding, invalid `custom_actions`
  silently dropped) rather than crashing (`sculptor/sculptor/config/user_config.py`).

---

## 5. External integration contracts (→ SPEC §5, §6, §7.6, §8)

Each external boundary is a contract the product upholds, **including its failure modes** — the spec
describes the happy path and the error *surfaces*; this section pins the contract and the degradation
rules behind them.

### 5.1 Git host providers

- **REQ-INT-001 (MUST).** The PR provider is **GitHub**, detected from the `origin` remote hostname
  (parsing SSH and HTTP(S) forms): a hostname containing **"github"** → GitHub via **`gh`**. Any other
  host has **no** PR surface (`SPEC.md` §7.6; `sculptor/sculptor/web/pr_polling_service.py`). The
  **target-branch** selector is *not* gated on the provider, however — it is host-independent and
  available on every repo, including repos with no remote (which offer the repo's local branches as
  targets); only opening a PR requires a detected GitHub remote (`SPEC.md` §7.2 / §7.5;
  `sculptor/sculptor/web/repo_polling_manager.py` target-branch fallback).
- **REQ-INT-002 (MUST).** Operations performed via `gh`: **list** PRs for a branch, **view** a PR's
  status-check rollup, **reviews/approvals**, and **unresolved comments**; **push** the branch and
  **open** a PR; poll status thereafter (`gh pr list/view`).
- **REQ-INT-003 (MUST).** The failure taxonomy is classified and surfaced distinctly (not collapsed
  into "error"): **cli_missing**, **not_authenticated**, **rate_limited** (→ 60 s host cooldown),
  **network_error** (permanent) vs **transient** (retried once)
  (`sculptor/sculptor/web/cli_status_utils.py`, `pr_polling_service.py`). Each maps to the actionable
  warning/info button states in `SPEC.md` §7.6.
- **REQ-INT-004 (SHOULD).** **Remote-repo clone (GitHub).** With `gh` authenticated, Sculptor lists
  the user's accessible repos via `gh api /user/repos` (browse shows a first page; a non-empty query
  paginates) and clones a chosen repo — or a pasted HTTP(S)/SSH/`git`-scheme clone URL — into a
  default parent dir under the Sculptor folder (`repos/`, with a per-provider `github/` subdir),
  editable before cloning. A missing/unauthenticated `gh` degrades to a "not configured" state offering
  manual-URL paste, never a crash; a clone whose destination already exists offers an **add-as-local**
  fallback (`sculptor/sculptor/web/remote_repos.py`; `SPEC.md` §7.1 / §7.2).

### 5.2 Agent model CLIs

- **REQ-INT-021 (MUST).** **Claude** is launched as a long-lived process speaking **stream-json over
  JSONL** on stdin/stdout (with `--verbose`, hook events, MCP config, and `AskUserQuestion`/`ExitPlanMode`
  disallowed so Sculptor renders those itself); resumed with `--resume <session_id>`. Session files at
  `~/.claude/projects/-code/<session_id>.jsonl` are validated (≥1 user/assistant message with matching
  `sessionId`) and **a corrupt tail is tolerated** by reading the valid prefix
  (`sculptor/sculptor/agents/default/claude_code_sdk/process_manager_utils.py`). The contract — not the exact
  flags — is the requirement; flags track the upstream CLI (REQ-COMPAT-020).
- **REQ-INT-022 (SHOULD).** **Pi** is launched in **`--mode rpc`** with `--session-dir`/`--session-id`
  (same dir+id resumes); multiplexed JSONL channels (`response`, `extension_ui_request`,
  `AgentSessionEvent`); API keys injected from named env vars at startup and **never persisted**; a
  version mismatch raises a clear error (`sculptor/sculptor/agents/pi_agent/agent_wrapper.py`). Pi
  reports a live model catalog and supports **in-session model switching** via a `set_model` RPC
  between turns (a rejected switch raises `PiSetModelError` → HTTP 400, surfaced as a toast); a turn
  that ends in a **known-transient provider error** (overload, 429, 5xx/529, timeout) is retried
  automatically with exponential backoff (up to 4 attempts, honoring a user interrupt during backoff)
  rather than crashing the agent, exhausting to a re-runnable error message (`output_processor.py`).
- **REQ-INT-023 (MUST).** A missing binary for either CLI raises a specific, surfaced error
  (`ClaudeBinaryNotFoundError` / `PiBinaryNotFoundError`), not a generic failure.

### 5.3 Terminal-agent registration

- **REQ-INT-030 (SHOULD).** Registered terminal agents are TOML files under
  `<sculptor_folder>/terminal_agents/`, one per agent, keyed by **`registration_id` = filename stem**
  (must match `[a-z0-9][a-z0-9_-]*`), declaring **`display_name`** (required), **`launch_command`**
  (required), **`resume_command_template`** (optional), **`accepts_automated_prompts`** (optional,
  default false) (`sculptor/sculptor/services/terminal_agent_registry/registry.py`).
- **REQ-INT-031 (SHOULD).** Placeholders are substituted by literal replacement (not `.format()`):
  `{sculptor_directory}` and `{terminal_agents_directory}` in `launch_command`; those plus **at most
  one** `{session_id}` in `resume_command_template`; unknown placeholders are rejected. The directory
  is **re-read on demand** (no restart needed to add an agent), and launch params are **stamped onto the
  agent at creation** so it survives later edits/deletion of the file (`SPEC.md` §7.3.2; `registry.py`).

### 5.4 `sculpt` CLI ↔ backend

- **REQ-INT-040 (SHOULD).** `sculpt` reaches the local backend at `http://localhost:<port>` where port
  = **`SCULPT_API_PORT`** (default **5050**), or an explicit `--base-url`; it fetches a session token
  and sends it as the `x-session-token` header. A connection failure exits with a clear "could not
  connect to Sculptor server" message (`tools/sculpt/sculpt/auth.py`).
- **REQ-INT-041 (SHOULD).** The CLI client is **generated** from the backend OpenAPI schema (same
  contract as the GUI client) — see `SPEC.md` §10.7 and the Appendix. Env-var defaults
  (`SCULPT_WORKSPACE_ID`, `SCULPT_AGENT_ID`, `SCULPT_PROJECT_ID`) and short-prefix IDs work as in
  `SPEC.md` §8.

### 5.5 Environment-variable injection

- **REQ-INT-050 (SHOULD).** Sculptor loads a **global `~/.sculptor/.env`** and a **per-repo
  `.sculptor/.env`**, with **project values overriding global**, injecting them into agent/terminal
  environments; the format supports `KEY=value`, `export KEY=value`, quotes, and `#` comments
  (`sculptor/sculptor/services/workspace_service/environment_manager/env_file_parser.py`; `SPEC.md` §7.10). An
  override toggle governs whether these replace pre-existing variables.

### 5.6 jj (Jujutsu)

These hold only for repositories that use jj (`SPEC.md` §7.14; REQ-COMPAT-024). Paths are under
`sculptor/sculptor/services/workspace_service/vcs/` unless given in full.

- **REQ-INT-060 (MUST).** **Colocation.** Sculptor colocates a repository by running
  `jj git init --colocate` in it, only on the user's confirmation or a Retry after a failed attempt, and
  never on a repository jj already
  reads as colocated; the checked-out git branch stays checked out and no remote bookmark is tracked
  (`init_colocated`, `jj_repo_queries.py`; covered by
  `test_init_colocated_keeps_the_git_branch_checked_out_and_tracks_no_bookmark`). The run may take up
  to **600 s** (`COLOCATION_INIT_TIMEOUT_SECONDS`). Git submodules, Git LFS, a `.jj` not colocated with
  the `.git`, and a stopped git merge/rebase/cherry-pick/revert block it; git hooks and a sparse
  checkout are warnings (`sculptor/sculptor/services/project_jj_state_service/colocation_preflight.py`).
  Every repository jj route answers **409** "Cannot read the repository: …" when the repository cannot
  be read. Colocating, turning the use-jj switch on, and listing bookmarks also answer **412** while jj
  is unavailable, and **409** for a pre-flight blocker or a repository that is not colocated; the
  pre-flight itself reports jj's unavailability in its answer instead
  (`sculptor/sculptor/web/project_jj_routes.py`).
- **REQ-INT-061 (MUST).** **Workspace creation.** A jj workspace is made with
  `jj workspace add --no-colocate --name <workspace id> -r <base> --sparse-patterns full <dir>` and holds
  no `.git` (`jj_repo_queries.py`). Its base is the source if given, else the target; a base must be a
  local bookmark (`main`), a remote bookmark (`main@origin`), or a full commit id — git-style refs such
  as `origin/main` are refused with HTTP 400 (`jj_revsets.py`; `WorkspaceBaseNotFoundError`,
  `sculptor/sculptor/services/workspace_service/default_implementation.py`). The default target is the
  first remote bookmark on jj's `trunk()`, else local `main`, else `master`. The requested bookmark name
  must be a valid git branch name without `@` that no local, remote or git branch already uses (HTTP
  400 / 409, `_validate_workspace_creation_request`, `sculptor/sculptor/web/app.py`); it is checked
  before the base, so a request with both wrong gets the name's error.
- **REQ-INT-062 (MUST).** **Process environment.** Starting or resuming a jj workspace's environment —
  for a chat or terminal agent, or to re-run the setup command — first passes a jj readiness check and
  is refused while jj is unusable. Creating a jj workspace, re-running its setup command, updating a
  stale working copy, and the repository jj routes that colocate, turn the use-jj switch on or list
  bookmarks answer **412** with the same reason sentence; reads such as the revision list, and a
  discard, run jj without that check (`_prepare_vcs_for_launch`, `sculptor/sculptor/services/workspace_service/default_implementation.py`;
  `sculptor/sculptor/services/jj_availability.py`). Processes in a jj workspace get `internal/jj-bin`
  first on `PATH`, `GIT_CEILING_DIRECTORIES` set to the workspace's parent directory so git cannot find
  an enclosing repository, and `GH_REPO` naming the GitHub repository when `origin` is on GitHub; chat
  agents also get `JJ_EDITOR=false` (`jj_workspace_vcs.py`). Terminals take these only where the user
  has not set them.
- **REQ-INT-063 (SHOULD).** **State polling.** The jj poller runs a cycle every **3 s**, re-reads a
  repository only when its jj operation heads, its member workspaces, or a member's target change, and
  forces a re-read every **20** cycles; its reads never snapshot a working copy. It does nothing while
  Sculptor's jj cannot read a repository (not installed, not running, or an unsupported version), and
  keeps reading through a blocker that stops only writes, such as a missing author identity
  (`can_jj_read`, `sculptor/sculptor/services/jj_availability.py`;
  `sculptor/sculptor/services/workspace_service/jj_workspace_poller.py`).
- **REQ-INT-064 (MUST).** **Pull requests.** A jj workspace's pull request is looked up with `gh`, taking
  the workspace's bookmarks in rank order as the head and the target bookmark's name as the base (`main`
  for `main@origin`), and only for a GitHub `origin` (`jj_workspace_vcs.py`;
  `sculptor/sculptor/web/pr_polling_service.py`). Sculptor never runs `jj git export`: a push from a jj
  workspace reaches the remote at once, and the user's own checkout gains the git branch when the user
  next runs a jj command there.
- **REQ-INT-065 (MUST).** **Deletion.** Deleting a jj workspace runs `jj workspace forget`, removes its
  directory, and forgets (`jj bookmark forget --include-remotes`) the workspace's own bookmarks as the
  branch-deletion policy selects; it deletes no remote branch and abandons no revision. Bookmarks on the
  target or on another workspace's stack are never forgotten (`jj_workspace_vcs.py` `remove_checkout`).
  At startup, a jj workspace is forgotten only when its name is a Sculptor workspace id that no live
  workspace owns and its directory is gone
  (`sculptor/sculptor/services/workspace_service/jj_orphan_sweep.py`).
- **REQ-INT-066 (SHOULD).** **Snapshot limit.** The configured limit (REQ-NFR-054) is written to each jj
  workspace's own jj config as `snapshot.max-new-file-size` when the workspace is created and each time
  its environment resumes (`jj_workspace_vcs.py`, `jj_repo_queries.py`).

---

## 6. Security, privacy & telemetry (→ SPEC §9.1, §9.6, §9.7)

- **REQ-SEC-001 (MUST).** **Trust boundary.** By default an agent works only inside its isolated
  workspace copy and MAY run real shell commands there; **nothing is pushed to a remote and no PR is
  opened without an explicit user action**. In-place mode (editing the real checkout) and the
  container/remote backend are the deliberate, opt-in exceptions (`SPEC.md` §9.1). This boundary holds
  for both the GUI and `sculpt`. Colocating a repository with jj writes a `.jj` into the user's own
  checkout only after the user confirms the "Initialize jujutsu colocation" dialog (or clicks Retry
  after a failed attempt), and Sculptor
  never deletes the repository's `.jj` directory or undoes a colocation
  (`sculptor/frontend/src/pages/settings/components/JjColocationDialog.tsx`,
  `sculptor/sculptor/services/project_jj_state_service/project_jj_state_service.py`).
- **REQ-SEC-002 (MUST).** **Local-first, single-user.** Code and secrets stay on the user's machine;
  Imbue does not store repositories or train on user code (`SPEC.md` §9.6). Pi API keys and similar
  secrets are read from the environment and **never persisted to config** (REQ-INT-022).
- **REQ-SEC-003 (MUST).** Build & distribution security: the macOS artifact is **signed and notarized**
  (`.dmg`); releases are **tag-driven** with the version checked against build context so a tag build
  cannot publish an inconsistent version (`SPEC.md` §11.2–§11.3).
- **REQ-SEC-004.** **Extension trust model.** The extension system (on by default, gated
  on the `enableExtensions` flag, default `true`; the
  flag is toggled at the top of the Extensions settings section) runs extension code **in the
  renderer with the same privileges as Sculptor's own UI**; a URL extension source is re-fetched on
  every load, so the user trusts whatever it serves at load time. Adding an extension source is
  therefore equivalent to running that code, documented in `SECURITY.md`. Of the bundled extensions
  only **Linear** is enabled by default; the others (**Sculpty**, **Pomodoro**) ship disabled. The
  SDK's `openExternal` is restricted to **`http(s)`** URLs
  (`sculptor/frontend/src/extensions/sdk/actions.ts`).
  In the packaged app the renderer and its extensions are served from a single secure custom origin
  (`sculptor://app`) rather than `file://` (`sculptor/frontend/src/electron/appProtocol.ts`).
  Extensions load from the Sculptor folder's `extensions/` directory or user-added URL sources;
  precedence is local-disk > URL > bundled for the same extension id (`SPEC.md` §7.13).
- **REQ-SEC-010 (MUST).** **Telemetry is consent-gated.** Error reporting (Sentry, frontend-only) and
  product analytics (PostHog) are each gated on explicit consent flags
  (`is_error_reporting_enabled`, `is_product_analytics_enabled`, `is_session_recording_enabled`,
  `is_telemetry_level_set`, `is_privacy_policy_consented`) and the choice persists across restarts
  (`sculptor/sculptor/config/user_config.py`; `SPEC.md` §9.7). Product telemetry masks private content
  (file/branch names, prompts).
- **REQ-SEC-011 [Unspecified].** **Default-state discrepancy.** `SPEC.md` §7.1/§9.7 describe telemetry
  as *opt-out / on by default*, but the stored consent flags **default to `false`** until the user
  makes a choice. Which is authoritative (the onboarding default vs. the persisted default) is
  unresolved, and spec and code should be reconciled. → OPEN-8 (§7).

---

## 7. Open questions & unspecified behaviors

Consolidated from the **[Unspecified]** tags above — points where the product currently pins **no**
value, so this specification is genuinely incomplete until each is decided and the relevant requirement
updated.

| ID | Open question | Requirement |
|---|---|---|
| OPEN-1 | Streaming & interaction **latency budgets** + how they're measured | REQ-NFR-004 |
| OPEN-2 | **Concurrency caps** (max agents / workspaces / subagent fan-out), or a documented "safe uncapped" resource model | REQ-NFR-012 |
| OPEN-3 | Custom-backend **restart backoff schedule** | REQ-NFR-041 |
| OPEN-4 | Max **attachment count** per message | REQ-NFR-052 |
| OPEN-5 | Supported **minimum macOS version** and **Linux glibc** floor | REQ-COMPAT-003 |
| OPEN-6 | **Minimum git version** | REQ-COMPAT-021 |
| OPEN-7 | **Data back-compat horizon** — which prior `~/.sculptor` DB/folder versions are guaranteed readable | REQ-DATA-020 |
| OPEN-8 | Telemetry **default state** — reconcile spec's opt-out/on-by-default with the code's default-false consent flags | REQ-SEC-011 |

These complement, and do not duplicate, `SPEC.md` §12 (which tracks the §9-product-vs-§10-substrate
line); resolving §12 may add or retire requirements here.

---

## Appendix — relationship to the test & quality substrate

The verification machinery the product depends on (FakeClaude determinism, the Playwright POM +
`ElementIDs` test-id contract, the fidelity tiers, ratchets, contract generation, migration version
tests, diagnosability) is documented in `SPEC.md` §10 and is **not** re-specified here — but note that
several requirements above are only *checkable* because that substrate exists: REQ-FUNC-100 (scenarios
as acceptance), REQ-DATA-012/013 (migration + frozen-schema tests), REQ-INT-041 / REQ-COMPAT-014
(generated cross-surface clients). Treat `SPEC.md` §10 as the binding companion to this document.
