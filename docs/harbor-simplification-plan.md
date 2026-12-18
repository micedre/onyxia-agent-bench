# Simplify onyxia-agent-bench on Harbor: delete the legacy harness, flatten the package, lighter tasks, use more of Harbor

> Branch `feat/harbor-rewrite`. Plan approved on 2026-12-18. This file is the source of truth for phase 7 of
> `docs/harbor-rewrite-plan.md`: read the **Progress** section at the end before resuming; tick a box and commit at the end
> of each step.

## Context

On `feat/harbor-rewrite`, phases 0–5 are done and phase 6 (parity, re-baselines) has produced its results.
The repo still carries two harnesses side by side:
- **legacy** (`bench/runner.py`, the drivers, `k8s.py`, `configs.py`, `agents.py`, `mlflow_logging.py`, ~1,900 lines plus ~1,800 lines of tests, an Argo template and 4 scripts);
- **Harbor** under `bench/harbor/`.

Compatibility shims keep both alive: `configs.materialize` / `agents.materialize_claude`, the layer manifest code in `grading.py`, `RunResult` / `cell_status` / `PULL_FAILED_MARKER`, `conftest.make_ws(layer=)`, and tests that pin Harbor results to the legacy ones.

Writing a task is also heavy. Each `task.toml` carries ~25 lines of plumbing:
- `artifacts`;
- `[verifier.environment]`, which repeats the workdir;
- two role markers.

On top of that, every task has copies of `test.sh` and `.harborignore`. The reference solutions sit as strings inside the pytest files.

The user doesn't care about legacy runs. The aim:
1. one harness and a simpler layout;
2. tasks that hold only their content;
3. let Harbor do what it already does, instead of our custom code.

Reading Harbor 0.28.0 showed several such overlaps:
- **Agent keys.** `agents[].env` with `${VAR}` templates is resolved on the host and injected into every agent exec (`scoped_exec_env` → our `_merge_env`, never into the verifier). Only the templates are saved in `config.json`, and `Trial._scrub_jobs_dir` scrubs the values out of every trial file. Covered keys match `KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH`. Today we do this by hand: a k8s Secret, its lifecycle, cleanup in the plugin and in Argo, plus `redact.py`.
- **Artifacts.** Harbor merges job-level `artifacts` into each task's (`[*task.config.artifacts, *config.artifacts]`, in run and in regrade).
- **Verifier environment.** With `environment_mode = "separate"` and no `[verifier.environment]`, the verifier environment is a deep copy of `[environment]`, workdir included (`resolve_effective_verifier_env_config`).
- **Sandbox role.** Harbor names the agent sandbox session `<trial>__env`, and the verifier's `<trial>__verifier__…` (possibly truncated); a role marker is no longer needed.
- **Resources.** `cpus/memory_mb`, `override_*`, `--cpus/--memory` (request / limit / guarantee) through `resource_capabilities()` and `_resource_{request,limit}_value`.
- **Preflight.** `check_model_credentials` runs per agent before any trial is queued.
- **Plugins.** An entry point in the `harbor.plugins` group makes `--plugin bench` work.
- **opencode 2.x.** The stock `OpenCodeV2` agent.
- **Oracle.** `solution/solve.sh` + the `oracle` / `nop` agents, Harbor's standard way to check a task.
- **Constraints found:**
  - a local dataset silently skips a task without `tests/test.sh`, and symlinks leaving the task are refused, so the `test.sh` copies stay;
  - `.harborignore` only applies inside `tests/` / `solution/`, so there is no dataset-level file.

User decisions (2026-12-18):
- layout `bench/` + `bench/core/` (shipped as a whole to the verifier);
- opencode 2.x only;
- Harbor resources: the value is a **limit**, plus a request floor kwarg (Burstable);
- portability to stock Harbor environments is **not** a goal;
- artifacts declared **at job level**;
- reference solutions moved to `solution/` (the ~9 that exist).

Unchanged:
- grader logic, instructions, fixtures, ladder and layers;
- `stats.aggregate`;
- report and summary format, so `bench compare` still reads every committed `runs/*`.

## Targets

**Package**
```
bench/
  __init__.py  __main__.py  cli.py        list, job, ingest, compare, task new|sync
  core/        shipped AS A WHOLE to /opt/bench-lib; imports only stdlib, yaml, bench.core
    schema.py  grading.py  outcome.py  transcripts.py  registry.py
    common.py      (+ git identity from cellenv.py)
    benchlib.py    write_lib / lib_digest over bench/__init__.py + bench/core/** (no file list)
    grade_main.py  entry point of tests/test.sh
  task_template/                            scaffold of `bench task new`
  layers.py  workspace.py
  agents.py  sandbox_k8s.py  sandbox_local.py  plugins.py
  jobgen.py  ingest.py  stats.py  report.py  compare.py  mlflow_log.py
tasks/test.sh  tasks/metric.py              canonical test.sh, job metric
```

**A task**
```
tasks/t13_join_cog_epci/
  task.toml            ~15 lines + rationale comments (below)
  instruction.md
  environment/fixtures/  environment/untracked/      unchanged (git-committed / not committed)
  tests/test.sh        exact copy of tasks/test.sh (Harbor requires it; checked by a test)
  tests/grade.py  tests/ground_truth.json
  solution/solve.sh  solution/agreg.py               reference solution (when one exists)
```
```toml
schema_version = "1.4"
[task]
name = "onyxia-agent-bench/t13_join_cog_epci"
[metadata]
suite = "model"
tags = ["..."]
budget_tokens = 150000
budget_s = 180
[agent]
timeout_sec = 900.0
[environment]
docker_image = "ghcr.io/micedre/onyxia-agent-bench-pod:…-opencode2.6.1"
workdir = "/tmp/bench-cell"
[verifier]
timeout_sec = 900.0
environment_mode = "separate"
```
Gone from `task.toml`: `artifacts` (moves to the job), `[verifier.environment]`, `env = { BENCH_SANDBOX_ROLE = … }`. `cpus` / `memory_mb` appear only in a task that needs more than the sandbox defaults. `tests/.harborignore` disappears.

## Work plan

Each step is one commit on `feat/harbor-rewrite`, message in French, ending with the `Co-Authored-By` line. `uv run pytest` and `ruff` must pass after every step. Known local failure: t07 Quarto. No push without the user's OK.

### Step 0: write this plan into the repo first, then tag (before any code change)
- **First action after approval:** copy this plan verbatim to `docs/harbor-simplification-plan.md` (English, like `docs/harbor-rewrite-plan.md`).
  - Add a header: "Branch `feat/harbor-rewrite`. Plan approved on 2026-12-18. Source of truth for phase 7: read **Progress** before resuming; tick a box and commit at the end of each step."
  - Add a **Progress** section at the end: one checkbox per step 0–12, with room for dated notes (decisions, surprises, commit ids).
- In `docs/harbor-rewrite-plan.md`, both Progress lists: Phase 7 becomes "Phase 7 — simplification, see `docs/harbor-simplification-plan.md`", and §"Phase 7 — Delete the old plumbing" points there.
- Memory `harbor-rewrite-branch.md` (+ its `MEMORY.md` line): resume phase 7 by reading `docs/harbor-simplification-plan.md` Progress.
- Before committing, `git tag legacy-harness-v0` on the current HEAD (`7cbd4ec`, the last state with the legacy harness intact, as the plan requires before phase 7). The tag stays local unless the user asks to push.
- Commit just these docs ("Phase 7 Harbor : plan de simplification"), so a later session can pick up even if this one ends.
- After each later step: tick its box in `docs/harbor-simplification-plan.md` in the same commit, with a one-line note.

### Step 1: delete the legacy harness (phase 7)
- **Delete:** `bench/{runner,opencode_driver,claude_driver,agents,configs,mlflow_logging}.py`, `bench/k8s.py`, the `run`/`regrade` commands, `argo/benchmark-workflowtemplate.yaml` + `benchmark-run.yaml`, `scripts/{merge_runs,regrade_from_mlflow,harness_parity}.py`, `spike/`.
- **Move before deleting:**
  - what `sandbox_k8s.py` still uses from `k8s.py` (`sanitize_label`, `kubectl_apply`, `wait_pod_ready` + `_pod_names` / `wait_pod_exists`, `diagnose_job`, labels, `DEFAULT_POD_IMAGE` / `UPSTREAM_POD_IMAGE`) and `DEFAULT_POD_CLAUDE_VERSION` go into `sandbox_k8s.py`;
  - `_T01_GOOD` (in `opencode_driver.py`, used by `test_tasks.py`) goes to `tasks/t01_s3_parquet/solution/pipeline.py`, ahead of step 7.
- `schema.py`: drop `cell_status`, `PULL_FAILED_MARKER`.
- `grading.py`: drop `_layer_injected_files` / `LAYER_FILES_MANIFEST`, and **keep** the path exclusions (`.opencode`, `.claude`, `prompts`, `AGENTS.md`, `CLAUDE.md`, `opencode.json`). Drop `conftest.make_ws(layer=)`.
- `bench/harbor/cli.py` merges into `bench/cli.py`; `select_tasks` stays in `jobgen` only.
- Remove the generators of deleted tasks (t15, t16, t19, t20, t24) from `scripts/gen_task_fixtures.py`.
- **Tests:**
  - delete the legacy-only ones: `test_cell_status`, `test_pull_back`, `test_pod_claude`, `test_smoke`, `test_runner_breaker` (its report part goes to a report test), `test_regrade_from_mlflow`, `test_cell_env` (make sure the sandbox tests cover git identity);
  - port the rest:
    - `test_claude_agent` → `test_parser` / `test_layers`;
    - `test_suite_selection` → `jobgen.select_tasks`;
    - `test_argo_workflow` → its generic checks on the remaining template;
  - `test_layers`: drop the global == legacy equality; `test_harbor_grade_main`: drop the parity with `runner.grade_run`.

### Step 2: restructure into `bench/` + `bench/core/` (moves only)
- `git mv` following the layout above; `cellenv.py` → `core/common.py`; `bench/harbor/` disappears.
- Rewrite the imports of the 21 `tests/grade.py` and of `tests/resources/harbor_graded` to `bench.core.*` (sed).
- `tasks/test.sh` (canonical, moved from `bench/harbor/test.sh`) calls `python3 -m bench.core.grade_main`; resync the copies.
- `core/benchlib.py`: `write_lib` copies `bench/__init__.py` + `bench/core/` (without `__pycache__`), and `lib_digest` hashes that same set. `BENCH_LIB_FILES` disappears.
- `tests/test_core_isolation.py`:
  - an AST check that `bench/core` imports nothing outside stdlib, `yaml` and `bench.core`;
  - every task graded from a copy of `bench/core` alone.
- Update the import paths in `jobgen.py`, the Argo template, the tests and the scripts.

### Step 3: installable package, Harbor plugin by name
- `pyproject.toml`: `[build-system]` with hatchling (`packages = ["bench"]`), `[project.entry-points."harbor.plugins"] bench = "bench.plugins:BenchPlugin"`, then `uv lock`.
- Remove `PYTHONPATH=.` everywhere (`jobgen.command`, Argo, tests). The printed command becomes `HARBOR_TELEMETRY=off harbor run -c <cfg> --plugin bench`.

### Step 4: agent keys through Harbor (no k8s Secret, no `redact.py`)
- **`jobgen.py`:** each agent gets `env = {K: "${K}"}` (the keys of today's `secret_keys()`); the allowlist (`ALLOWED_SECRET_KEYS`) moves here. A missing variable fails at `harbor run` start, before any pod.
- **`sandbox_k8s.py`:** delete `ensure_secret`, `delete_secret`, `_SECRETS_READY`, `resolve_secret_name`, the `secret_keys` / `secret_name` options, `envFrom`, the Secret part of `preflight()`. The keys arrive through `_merge_env`, in the exec script on stdin.
- **`sandbox_local.py`:** delete `secret_keys` / `_secret_env`.
- **`common.py`:** delete `secret_data_from_env`. `BENCH_IMAGE` goes only to the verifier: the image name pointed agents at the public repo and its graders.
- **`plugins.py`:** delete `_delete_agent_secret`. **Argo:** no more `secrets` in the cleanup. **`rbac.yaml`:** drop the secrets verbs.
- **Delete `redact.py`** and its tests; `ingest` and `mlflow_log` read trial files already scrubbed by Harbor.
- **Tests:**
  - fake kubectl: key on the agent exec's stdin, never in argv, the manifest or the verifier;
  - a local `harbor run` with a fake binary that prints `env`: no raw key left in the trial directory. Mutation check.

### Step 5: Harbor-native resources (limit) with a request floor
- **`sandbox_k8s.py`:**
  - `resource_capabilities()` = cpu/memory request + limit, fractional cpus;
  - limit = `_resource_limit_value(r, auto_mode=LIMIT)`, falling back to the sandbox default (`cpu_limit="2"`, `mem_limit="8Gi"`) when neither the task nor the job gives a value;
  - request = `_resource_request_value(r, auto_mode=LIMIT)`, falling back to the floor (`cpu_request="500m"`, `mem_request="2Gi"`, capped at the limit).
  - So a task with special needs declares `cpus` / `memory_mb`; `--override-cpus` / `--override-memory-mb` change a run; `--memory guarantee` gives a Guaranteed pod.
- **`bench job`:** the `--cpu-*` / `--mem-*` flags give way to `--override-cpus` / `--override-memory-mb` (→ `environment.override_*`) and `--cpu-request` / `--mem-request`.
- **Argo:** `trial_cpus` / `trial_memory_mb` (empty = default) + floors.
- The local sandbox ignores resources.
- Test: fake-kubectl manifests for each case (default, task value, override, guarantee).

### Step 6: minimal tasks
- **Artifacts at job level:** `jobgen` sets `artifacts` (workspace `/tmp/bench-cell` with its excludes, `bench-transcript.ndjson`, `bench-agent.json`; constants in `core/common.py`) and removes them from every `task.toml`. Without them, grading finds no `.git`: no reward, invalid trial (loud).
- **Roles without markers:**
  - `common.detect_role(session_id)`: agent iff `session_id.endswith("__env")` (Harbor names it `f"{trial_name}__env"`), otherwise verifier;
  - delete `ROLE_ENV`, `[verifier.environment]` and both `env` markers from `task.toml`;
  - `test_harbor_contract.py` pins both namings (`trial.py`) and that `[verifier.environment]` is absent → deep copy of `[environment]` (`resolve_effective_verifier_env_config`).
- **No more `tests/.harborignore`:** `registry.load_grade_fn` imports with `sys.dont_write_bytecode = True` (no `tests/__pycache__` after a local grading), so delete the 21 copies. A test checks that grading a task writes nothing into `tests/`.
- **`bench task sync`** (replaces `scripts/migrate_tasks_to_harbor.py`): copies `tasks/test.sh`, sets `docker_image = DEFAULT_POD_IMAGE`; `--check` mode for CI. **`bench task new <id> [--suite]`:** creates the folder from `bench/task_template/` (minimal `task.toml`, `instruction.md`, `tests/{test.sh, grade.py}` skeleton using `bench.core.grading`, `environment/fixtures/`, `solution/solve.sh` stub). The template sits outside `tasks/`, since Harbor would take it for a task.
- Rewrite the 21 `task.toml`: drop the plumbing, keep metadata and rationale comments. Remove the "converted by migrate_tasks" headers.
- **`tests/test_task_format.py`:**
  - Harbor parses every task and `Task.is_valid_dir` accepts it;
  - image = default, workdir, separate verifier, no `[verifier.environment]` / `artifacts` / marker;
  - `test.sh` identical to the canonical one;
  - ground truth never under `environment/`;
  - executable `solve.sh` when `solution/` exists.

### Step 7: reference solutions as Harbor oracles
- Move the inline solutions from the tests into `tasks/<t>/solution/`:
  - `T13_GOOD`, `T17_GOOD`, `T21_GOOD` (`test_outcome_tasks.py`), plus those of t14, t18, t23;
  - `GOOD_T25`, t26 (`test_candidate_tasks.py`);
  - t01 (step 1).
  - Layout: `solve.sh` copies the files of `$(dirname "$0")` into `$BENCH_WORKDIR` and runs them / commits as the solution expects. Script contents are not rewritten by the local sandbox: use `$BENCH_WORKDIR` and `dirname`, never hard-coded paths.
- The tests read these files. The naive variants (`*_NAIVE = GOOD.replace(...)`) are derived from them, and the negative tests stay.
- **New `tests/test_oracles.py`:**
  - for each task with `solution/`: initial workspace (`build_initial_workspace`) → `solve.sh` → `grade_main` → `combined` ≥ the threshold of that task's current tests (1.0 in most cases);
  - for every task, empty workspace (nop) → low score (generalizes `test_all_tasks_handle_empty_workspace`).
- A real `harbor run -a oracle -e bench.sandbox_local:LocalProcessEnvironment` on one task (end to end).
- The command to check the whole dataset is documented: `harbor run -p tasks -a oracle -e bench.sandbox_local:LocalProcessEnvironment -c <job-config with artifacts>`.
- Transcript-graded tasks (t10) and tasks with no solution are skipped.

### Step 8: opencode 2.x only
- The default image becomes `…-claude2.1.286-opencode2.6.1`: `DEFAULT_POD_IMAGE`, `task.toml` (`bench task sync`), the default `ARG` in `docker/pod/`, `test_pod_image_files.py`.
- `BenchOpenCode(_BenchAgent, OpenCodeV2)` with options derived from `OpenCodeV2Options`. It inherits the 2.x trajectory conversion and the 2.x `parse_version`. Our `configure()` and command (`--agent build`, no `--auto`) stay. `test_harbor_contract.py` is adapted.
- Delete the streaming memory sampler (`memory_sampler_command`, `summarize_samples`, `_sample_memory`, `MEMORY_LOG`, `SAMPLE_*`).
- **Keep:** `_memory()`, the transcript taken from the exec stream, and `_record_container_death`.
- The parser keeps the 1.x and 2.x tool names.

### Step 9: preflight inside `harbor run`
- `check_opencode` (GET `/models` + model declared in `configs/c0_bare/opencode.json`) → `BenchOpenCode.check_model_credentials`. `check_claude` + `agent_mismatch` → `BenchClaudeCode.check_model_credentials`. Cached per (class, model): 5 rungs = 1 call.
- Delete `bench/preflight.py`, `bench preflight` and the Argo step; port `tests/test_preflight.py`.

### Step 10: lighter sandbox and job generation
- The run label comes from the job folder (`trial_paths.trial_dir.parent.name`), so the `run_id` kwarg goes, along with `run_selector`, `sweep_run_jobs` and the preflight sweep. Pods still go away through `stop()`, `activeDeadlineSeconds` / TTL and the Argo cleanup by `bench/campaign` (kept).
- `jobgen.py` then only sets: agents (rungs, model, env), dataset + tasks, artifacts, `n_samples`, concurrency, build multiplier, retry `EnvironmentStartTimeoutError`, `override_error_policy`, metric, sandbox + `campaign`.

### Step 11: ingest without the legacy record machinery
- **`core/schema.py`:**
  - drop `RunResult`;
  - `GradeContext(workspace, transcript, files_changed, metrics)`: graders only read `ctx.metrics`, as checked;
  - `TaskSpec` without `grade_fn`: `registry` no longer imports any grader to list tasks.
- **`ingest.py`:** builds the record directly from `result.json` + `bench-agent.json` + `grade_report.json` + the re-parsed transcript, with the **same keys**.
  - `efficiency_checks(task, transcript, agent_s, status)`;
  - delete `build_rec`, `crashed_rec`, the kubectl branch of `agent_message`, `transcript_metrics`;
  - `STATUS_BY_EXCEPTION` + the `reward_valid` cross-check stay.
- **`plugins.py`:** the breaker reads `TrialResult` directly.
- **Golden test:** the summary of the synthetic job from `test_harbor_ingest.py` is identical before and after this step.

### Step 12: docs and memory
- **`README.md`** in French:
  - running a campaign: `bench job` → `harbor run … --plugin bench` → ingest, `harbor view`, `harbor job resume`, `bench compare`;
  - the local sandbox;
  - a rewritten **"Ajouter une tâche"** section: `bench task new`, fixtures/untracked, `grade.py` and its `bench.core` helpers, `solution/`, checking with oracle / nop and `pytest tests/test_oracles.py`, `bench task sync`.
  - Delete `--isolation`, `--workers`, `regrade`, `--dry-run`. Keep the catalogue and the methodology.
- `argo/README.md`, `.env.example`, docstrings.
- `docs/harbor-simplification-plan.md` (all ticked) and `docs/harbor-rewrite-plan.md`: tick phase 7 and add notes.
- Memory: `harbor-rewrite-branch.md` (phase 7 done; what's next).

## Critical files
- **Deleted:** the legacy modules, `bench/preflight.py`, `bench/harbor/redact.py`, `spike/`, 4 scripts (including `migrate_tasks_to_harbor.py`), ~10 test files, the legacy Argo template, 21 × `tests/.harborignore`.
- **Moved / rewritten:** `bench/harbor/*` → `bench/` + `bench/core/`; `bench/cli.py`; `bench/{agents,sandbox_k8s,sandbox_local,plugins,jobgen,ingest,stats,mlflow_log}.py`; `bench/core/{schema,registry,common,benchlib,grade_main}.py`.
- **New doc (step 0):** `docs/harbor-simplification-plan.md`, this plan + Progress; pointer from `docs/harbor-rewrite-plan.md` and from memory.
- **Tasks:** 21 × `task.toml` (minimal), `tests/grade.py` (imports), `tests/test.sh` (sync), new `solution/` (~9), `tasks/test.sh`.
- **Also edited:** `pyproject.toml`, `uv.lock`, the Argo template, `rbac.yaml`, `docker/pod/*`, `README.md`, `tests/test_{task_format,harbor_contract,core_isolation,outcome_tasks,candidate_tasks,tasks}.py`, new `tests/test_oracles.py`.
- **Reused:**
  - `layers.render_*`, `workspace.build_initial_workspace`;
  - `stats.aggregate`, `report.render_markdown`, `compare`, the parsers, the graders;
  - Harbor: `OpenCodeV2`, `ClaudeCode`, the `oracle` / `nop` agents, `_resource_*_value`, `scoped_exec_env`, `_scrub_jobs_dir`, job artifacts, `resolve_effective_verifier_env_config`, `check_model_credentials`, the `harbor.plugins` entry point.

## Verification
- After each step: `uv run pytest` (everything except the known local t07 failure) and `uv run ruff check`.
- **Core:** isolation by AST; every task graded from a copy of `bench/core` alone.
- **Tasks:**
  - `test_task_format.py`: Harbor parses and accepts the 21 minimal tasks;
  - `bench task sync --check` is clean;
  - `test_oracles.py`: solution ≥ threshold, empty workspace low;
  - a local `harbor run -a oracle` on one task gives a valid reward (workspace restored in the verifier thanks to the job artifacts, role detected without a marker).
- **Local end to end** (`test_harbor_pipeline.py`): `bench job --sandbox local` → `harbor run … --plugin bench` with the fake model → ingest. Then breaker → `harbor job resume … --plugin bench` → 6/6 valid.
- **Keys:** stdin / argv / manifest / verifier tests (fake kubectl), and a scrubbed trial directory after a local run where the agent prints `env`.
- **Resources:** expected manifests (default, task value, override, guarantee).
- **Ingest:** golden summary unchanged; `bench compare` still reads the committed `runs/*`.
- `harbor run --dry-run -c <generated config>` validates it.
- **Cluster** (only with the user's OK: push, re-apply the Argo template in the shared namespace): campaign on the graded probe, opencode C0/C4 × 2 seeds, fake model from the dev pod. Expect:
  - 4/4 valid;
  - no Secret created;
  - pods Burstable at 500m/2Gi → 2/8Gi;
  - ≤ 1 pod per trial;
  - verifier pods without an agent key or `BENCH_IMAGE`;
  - nothing left behind;
  - trajectories visible in `harbor view`.

## Out of scope (follow-ups to propose)
- **Egress NetworkPolicy** through Harbor's `network_mode = "allowlist"` / `allowed_hosts`, implemented by the k8s sandbox. It is the planned next fix after the agents' visits to GitHub and MLflow.
- **Solutions** for the tasks that don't have one yet; **re-baseline every model** on the new series (opencode 2.6.1).
- Map our exceptions onto Harbor's (`SandboxLikelyOutOfMemoryError`…), which would change the retry policy.

## Progress
- [x] Step 0 — plan written into the repo, tag `legacy-harness-v0` on `7cbd4ec` (local) (2026-12-18)
- [x] Step 1 — delete the legacy harness (2026-12-18)
- [x] Step 2 — restructure into `bench/` + `bench/core/` (2026-12-18)
- [x] Step 3 — installable package, plugin by name (2026-12-18)
- [x] Step 4 — agent keys through Harbor (no k8s Secret, no `redact.py`) (2026-12-18)
- [x] Step 5 — Harbor-native resources with a request floor (2026-12-18)
- [x] Step 6 — minimal tasks (job artifacts, no role markers, no `.harborignore`, `bench task new|sync`) (2026-12-18)
- [x] Step 7 — reference solutions as Harbor oracles (2026-12-18)
- [x] Step 8 — opencode 2.x only (2026-12-18)
- [x] Step 9 — preflight inside `harbor run` (2026-12-18)
- [x] Step 10 — lighter sandbox and job generation (2026-12-18)
- [x] Step 11 — ingest without the legacy record machinery (2026-12-18)
- [x] Step 12 — docs and memory (2026-12-18)

### Notes
(decisions, surprises, deviations from the plan, commit ids, with dates)

**2026-12-18, baseline.**
- `uv run pytest` fails at collection (`bench` is not importable: no build system) until step 3: use
  `uv run python -m pytest`.
- Ruff is not clean at the start of phase 7: ruff 0.16 enables more rules by default, and
  `uv run ruff check .` gave 97 errors on `7cbd4ec`. Rule for each step: no new error in the files it
  touches.

**2026-12-18, step 1.**
- Done as planned. The kubectl helpers and the image / Claude version constants now live in
  `sandbox_k8s.py`. `preflight.py` has its own copy of the 3 Claude helpers until step 9.
- `test_claude_agent.py` became `test_parser_claude.py` (parser only); its translation checks moved to
  `test_layers.py`. `failure_for()` replaces `cell_status` in the real-stream tests.
- `test_argo_workflow.py` now covers `harbor-workflowtemplate.yaml`: manifests, RBAC, and the script's
  parameter guards run with fake git/uv. The parity test in `test_harbor_grade_main.py` became "every
  task grades its initial workspace".
- `rm -rf spike` also removed the gitignored local `spike/jobs/` outputs.
- `scripts/gen_task_fixtures.py`: regenerating gives byte-identical fixtures except
  `t23_code_review/.../src/pipeline.py`, which was edited by hand after generation (header comment,
  import order). The committed file is kept; the generator is out of date for that one file.
- Result: pytest is green except the known local t07 Quarto failure; ruff is down to 35 errors.

**2026-12-18, step 2.**
- Done as planned: `bench/harbor/` is gone, `bench/cellenv.py` merged into `bench/core/common.py`,
  and the canonical `test.sh` lives at `tasks/test.sh`. `benchlib` ships `bench/__init__.py` plus every
  `bench/core/**/*.py`, with no file list to maintain.
- `tests/test_core_isolation.py` checks top-level imports only (AST). Lazy imports inside a function
  (pyarrow, mlflow in `outcome.py`, for the graders that read them) stay allowed: they only run when a
  task needs them.
- Known flake, older than phase 7: `test_outputs_on_disk.py::test_regenerated_gitignored_output_passes`
  can fail when git's background auto-maintenance (started by the fixture's commits) deletes
  `.git/objects/maintenance.lock` while `outcome.reexecute` copies the workspace. It passes on rerun.

**2026-12-18, step 3.**
- hatchling build plus the `harbor.plugins` entry point `bench`; `uv sync` installs the package in
  editable mode. Plain `uv run pytest` now works.
- Careful: plain `uv sync` drops the `grading` extra that the grader tests need. Use
  `uv sync --extra grading` locally. The Argo orchestrator keeps `uv sync --frozen`: it grades nothing.

**2026-12-18, step 4.**
- `jobgen.agent_keys()` / `agent_env()`: `${K}` templates in `agents[].env`, allowlist
  `ALLOWED_AGENT_KEYS`.
- No Secret any more (sandbox, plugin, Argo cleanup, RBAC with no `secrets` rule). `BENCH_IMAGE`
  goes to the verifier only.
- Harbor scrubs ANY value of a sensitive-named key, whatever its length (no minimum, unlike the old
  redact.py's 8 chars). A short test key (`"x"`) would turn every "x" in the trial files into
  `[REDACTED]`, so tests use long fake keys.
- The end-to-end test `test_agent_key_is_scrubbed_from_every_file_of_the_job` was mutation-checked
  two ways: a `sitecustomize` that disables `Trial._scrub_jobs_dir` makes it find the raw key, and
  removing `agents[].env` from jobgen leaves nothing redacted.
- `README.md` still describes the Secret: rewritten in step 12. `argo/README.md` is already updated.

**2026-12-18, step 5.**
- `OnyxiaK8sEnvironment._resources()` uses `_resource_limit_value` / `_resource_request_value`
  with `auto_mode=LIMIT`; the sandbox kwargs `cpu_limit` / `mem_limit` are the default limit,
  `cpu_request` / `mem_request` the floor.
- Explicit request above the default limit (`--memory request`): the limit rises to the request
  (k8s rejects request > limit).
- `bench job --override-cpus/--override-memory-mb` -> `environment.override_*`. Argo:
  `trial_cpus` / `trial_memory_mb`, empty = default.
- Tested through `EnvironmentFactory.create_environment_from_config`, exactly as a trial does.
  No task declares `cpus` / `memory_mb` today: default pods are unchanged (500m/2Gi -> 2/8Gi).

**2026-12-18, step 6.**
- `task.toml` now holds metadata, agent timeout, image + workdir and a separate verifier.
  Artifacts: `jobgen.JOB_ARTIFACTS` (constants in `core/common.py`). Hand-written test jobs
  must add them too.
- Role: `detect_role(session_id)`. `BENCH_SANDBOX_ROLE` is still exported by the sandboxes
  (diagnostics; the probe task checks it).
- No `.harborignore`: every grader import goes through `registry.load_grader_module`
  (`dont_write_bytecode`), including the test helpers in test_tasks, test_outcome_tasks and
  test_t02_outcome_grading. A full run leaves no `tasks/*/tests/__pycache__`.
- `bench task new|sync` live in `bench/authoring.py` (template `bench/task_template/`);
  `scripts/migrate_tasks_to_harbor.py` is deleted.
- t01 got its `solution/solve.sh` early: test_task_format requires one wherever `solution/`
  exists. Step 7 checks it as an oracle.

**2026-12-18, step 7.**
- 9 tasks have a `solution/`: t01, t13, t14, t17, t18, t21, t23, t25, t26. Each scores 1.0 in
  `tests/test_oracles.py`. The outcome and candidate tests read these files, and the naive
  variants derive from them.
- Per-task notes:
  - t14: `solution/agregat.py` is the fixture with the two targeted fixes; a test pins it equal
    to `_t14_fix(dtype=True, median=True)`.
  - t18: the notebook is untracked, so `rm`, not `git rm`.
  - t25: `solve.sh` copies the output that `analyse.py` would compute, computed on the local
    mirror (no S3 in tests).
  - t26: uses `Rscript` when present, else the reference CSV; `renv.lock` is a stub (R 4.6.1,
    no packages; the grader only checks that it exists).
- nop: `combined` ≤ 0.2 for every task, except t14 (≤ 0.75). Doing nothing on t14 gets 0.71:
  the buggy script re-executes (repro = 1) and its mean lands within tolerance for 11 of 13
  departements. That is a grader weakness, out of scope here: follow-up.
- End to end: `test_harbor_oracle_on_a_generated_job` runs the `bench job --sandbox local`
  config with `-a oracle --plugin bench` on t23. A manual run on t13 + t23 gave 2/2 valid at
  1.0; `-a nop` gave 2/2 valid at 0.0; `bench ingest` read the oracle job.
- The documented command differs from the plan's `-p tasks -e ...`: a `bench job` config already
  sets the dataset and the sandbox, so it is `harbor run -c <cfg> --plugin bench -a oracle`
  (README, a short paragraph until the step 12 rewrite). Under `oracle`, a task without
  `solution/` ends in error, so list only tasks that have one.

**2026-12-18, step 8.**
- `BenchOpenCode(_BenchAgent, OpenCodeV2)`, options from `OpenCodeV2Options`. It inherits the
  2.x `parse_version` and the trajectory normalisation (runs without `step_finish`).
- `get_version_command()` = `opencode --version`: the PATH binary that `run()` launches. V2
  would look first for its private install, then the `opencode2` alias. Also, the local sandbox
  maps all of `/tmp`, so an absolute `command -v` path under `/tmp` (the test fakes) gets
  rewritten.
- A 1.x binary: `_detect_version` returns None and `configure()` raises
  `BenchAgentMissingError` (excluded trial, never launched).
- `DEFAULT_POD_OPENCODE_VERSION = "2.6.1"` sets the tag `…-claude2.1.286-opencode2.6.1`, synced
  in the Dockerfile `ARG`, the 21 `task.toml` (`bench task sync`) and the Argo orchestrator
  image (a test pins it to `DEFAULT_POD_IMAGE`). README image facts corrected; full rewrite in
  step 12.
- Streaming memory sampler deleted. `_memory()` (peak, OOM counters) is kept, along with the
  transcript taken from the exec stream and `_record_container_death`.
  `scripts/opencode_memory_probe.py` stays: a standalone diagnostic that only reuses `_argv` /
  `_env`.
- The refusal test now asserts the 2.x behaviour only (both rungs continue after a refusal).
  The real-CLI tests pass with the host's opencode 2.5.1.
- **At merge:** `.github/workflows/pod-image.yml` rebuilds the `-opencode2.6.1` tag on `main`
  (main republishes its tags), replacing the digest `sha256:1e092a3a…` used by the re-baseline.
  Re-point it with the `restore_digest` input if the exact image matters.

**2026-12-18, step 9.**
- `_BenchAgent.check_model_credentials` checks agent vs model (no call), then
  `check_opencode` (GET `/models` + `undeclared_in_bench`) or `check_claude` (`claude -p`). It
  uses the `env` Harbor passes in: host env plus the resolved `agents[].env`, the very keys the
  trials get.
- One call per (agent, model) in the process (`_CHECKED`); failures are not cached. Refusal is a
  `ValueError`: Harbor prints it and exits 1 before the first trial, for `run` and `resume`.
  `regrade` skips it (derived job); `--skip-credential-checks` bypasses it. OK or skipped prints
  one `[bench] pre-controle …` line on stderr, because Harbor's logger drops INFO.
- `claude_argv()` is shared by the trial command and the Claude check, so their options cannot
  drift.
- `bench/preflight.py`, `bench preflight` and its `--base-url` helper are deleted. A custom
  endpoint is now just `OPENCODE_CUSTOM_*` in the env of `harbor run`.
- Argo: the step is gone. On a refused `harbor run`, its `pre-controle … refuse …` line becomes
  the workflow `result` (`echec : …`), next to the summaries of jobs that did run. A test runs the
  real bilan script through a fake `uv`.
- Tests:
  - `tests/test_preflight.py` ported, plus the Harbor path (`AgentFactory.run_preflight`: 5
    rungs = 1 call with the job's keys; refusal = ValueError; skip flag);
  - the contract test pins the call and the `ValueError` → exit 1 handling;
  - FakeLLM's `GET /models` lists `qwen4-35b-moe`, so the e2e tests keep the preflight on; the
    pipeline fixture starts one.
- Lint: 30 errors (was 34).

**2026-12-18, step 10.**
- `OnyxiaK8sEnvironment.run_label` = `sanitize_label(trial_paths.trial_dir.parent.name)`, the
  job folder: unique per job and kept by `harbor job resume`. It becomes the `bench/run-id`
  label. `bench/campaign` = the `campaign` kwarg if given, else the same job label.
- Deleted: the `run_id` option, `campaign_label`, `run_selector`, `sweep_run_jobs` and the sweep
  in `preflight()`, which now only checks kubectl, namespace and rights, and deletes nothing.
- A Job left by an interrupted execution is replaced when the same session starts, because
  `start()` deletes its own Job first. The others expire (`activeDeadlineSeconds`) or go with the
  Argo cleanup by `bench/campaign` (unchanged).
- `jobgen`: the k8s sandbox kwargs are just `{"campaign": name}`.

**2026-12-18, step 11.**
- The golden test went in first, in its own commit (`3bdd6a1`):
  `tests/resources/ingest_golden/{summary.json,report.md}`, from the code before this step. The
  rewritten ingest reproduces both byte for byte. To change them on purpose:
  `BENCH_REGEN_GOLDEN=1 pytest -k golden`, then review the diff.
- `schema`: `RunResult` is deleted. `GradeContext(workspace, transcript, files_changed, metrics)`
  (no grader read `ctx.run` / `ctx.task`). `TaskSpec` has no `grade_fn`: `discover_tasks` imports
  no grader (tested with a broken `grade.py`); callers use `load_grade_fn(task.tests_dir)`.
- `stats`: `efficiency_checks(task, transcript, agent_s, status)`. `build_rec`, `crashed_rec`,
  `transcript_metrics` and `agent_message` are deleted.
- `ingest.trial_record` builds the record itself, with the same keys in the same order.
  `agent_message(text, stderr)` lost its kubectl branch: the agent's stderr is its own file in
  the pod, never kubectl's.
- `plugins.py` is unchanged: the breaker already read `TrialResult` (`trial_outcome`).
- `bench compare` still reads the committed runs, legacy and Harbor alike.

**2026-12-18, step 12.**
- `README.md` rewritten around the Harbor flow:
  - `bench job` → `harbor run --plugin bench` → ingest, plus `harbor view`, `harbor job resume`,
    `harbor job regrade` and `bench compare`;
  - the two sandboxes, and a new "Ajouter une tâche" (`bench task new|sync`, `solution/`,
    oracle/nop);
  - methodology and catalogue kept, with their paths updated.
- `argo/README.md` rewritten for the Harbor template only. It says plainly that the phase 7 changes
  have not run on the cluster yet.
  - Update 2026-12-18: they have now run there, in campaign `phase7-check`: 4/4 valid, no Secret,
    Burstable pods, nothing left (details in `docs/harbor-rewrite-plan.md`, "Phase 7 validated on
    the cluster").
- Smaller doc fixes: `.env.example`, stale docstrings (runner, drivers, `configs.materialize`,
  `bench regrade`), and `configs/UPSTREAM_SYNC.md` (the per-agent model question is resolved).
- Found while documenting:
  - `harbor run` / `harbor job resume` don't read `.env`, so `bench job` now also flags keys
    found only in `.env` (`set -a; . ./.env; set +a`);
  - `bench task new --tasks-dir` without `test.sh` crashed halfway, and now refuses upfront;
  - the report pointed to `k8s_failure.txt` "dans le dossier des cellules". It now points to
    `exception.txt` / `k8s_failure__agent.txt` in the trial folder; the golden `report.md`
    changed on that one line.
- New test `test_regrade_rescores_a_job_with_the_current_graders`: `harbor job regrade` on a bench
  job (local sandbox) re-grades from the artifacts with the edited grader and reruns no agent.
  `bench ingest` reads the result. Jobs played by `oracle`/`nop` can't be regraded (no transcript
  artifact): Harbor refuses them with `RegradeError`.

