# Close the trial pods' network, fix two opencode 2.x behaviours, then re-baseline 4 models

> Branch `feat/harbor-rewrite`. Plan approved on 2026-12-18, after phase 7 (`docs/harbor-simplification-plan.md`).
> Source of truth for this work: read the **Progress** section at the end before resuming; tick a box and commit at
> the end of each step. The merge into `main` comes after, as a separate decision.

## Context

Phase 7 (simplification) is done, pushed and validated on the cluster (`phase7-check`, `9ce144c`). Before merging `feat/harbor-rewrite` into `main`, the user wants two things:
- the trial pods' network access fixed;
- a complete campaign on the models.

`docs/harbor-rebaseline-report.md` (points 7 and 8, "Accès réseau des agents") explains why the network matters. Trial pods have unrestricted egress. Agents used it to:
- read the bench's graders and the C4 context on GitHub, in 3 of 5 t03 C0 trials of the opencode 2.6.1 run;
- try default passwords on the namespace's MLflow and Postgres;
- call the Kubernetes API and the cloud metadata IP.

So t03's scores, at least, aren't reliable while egress is open. The same report found two opencode 2.x behaviours that distort a campaign:
- **`websearch`**: it asks for permission, the non-interactive run cancels it, and opencode exits 1 (`agent_error`).
- **Background jobs**: a background shell job that never ends makes `opencode run` wait until the 2,400 s timeout.

Facts gathered (2026-12-18):
- **CNI and DNS.** The cluster runs Calico, so standard NetworkPolicies are enforced, and we have the right to create them. DNS goes through NodeLocal DNS at `169.254.25.10`.
- **Gateway addresses.** The LLM gateway `llm.lab.sspcloud.fr` resolves to `192.168.253.151/.152`, the same IPs as the whole platform ingress (the user's MLflow, MinIO, Vault, the Onyxia API).
- **Harbor already models network access per task:**
  - `[environment] network_mode` (`no-network` / `allowlist` / `public`), `[agent]` / `[verifier]` phase overrides, `allowed_hosts`;
  - run-level `agents[].extra_allowed_hosts`;
  - sandbox capabilities (`disable_internet`, `network_allowlist_*`).
  - A static sandbox gets one policy per environment: `resolve_trial_network_plan` + `BaseEnvironment.__init__`, in `harbor/trial/network_policy.py` and `harbor/environments/base.py`.
  - ~~So a task with `[environment] network_mode="no-network"` + `[agent] network_mode="allowlist"` gives an agent pod with an allowlist (plus the run's hosts) and a verifier pod with no network.~~ Wrong for a static sandbox: see the step 2 note in Progress. The layout used is `[environment] network_mode = "allowlist"` + `[verifier.environment]` without network.
- **Models.** The gateway currently serves deepseek-4-1-flash, gemma4-26b-moe, qwen3-8-27b and qwen4-35b-moe. glm-5-3-flash is gone.
- **Duration.** One context-suite campaign (5 tasks × C0/C4 × 5 seeds, 4 workers) took 55 min to 1 h 35 per model in phase 6.

## Decisions (user, 2026-12-18)
- **Network:** a per-trial IP-level NetworkPolicy, driven by Harbor's `network_mode`.
  - The agent pod gets DNS + the model gateway; the verifier pod gets no network.
  - **Accepted, to document:** the gateway shares its IPs with the platform ingress, so MLflow / MinIO / Vault / Onyxia API stay reachable through it (credentials still required).
- **Models:** deepseek-4-1-flash, gemma4-26b-moe, qwen3-8-27b, qwen4-35b-moe.
- **Campaign:** `context` suite, C0/C4, 5 seeds per model, the phase 6 protocol, comparable to the existing runs.
- **Before the campaign:** deny `websearch` in C0, and stop opencode once it only waits on background jobs.
- **My defaults** (change at approval if needed):
  - every task is closed the same way, including package indexes. t04/t05/t26 lose PyPI/CRAN; they're not in this campaign. Per-task `allowed_hosts` is listed as a decision for before any `model`-suite campaign.
  - Trial pods also get ingress denied, so one trial pod can't reach another.
  - The two campaigns run 2 at a time.

## Steps (one commit each on `feat/harbor-rewrite`, French messages, `Co-Authored-By` line; tests + ruff baseline 30 after each)

### 0. Plan in the repo
- Copy this plan to `docs/harbor-network-rebaseline-plan.md` with a **Progress** section (one box per step, dated notes).
- Add a pointer from `docs/harbor-rewrite-plan.md`, and update the memory `harbor-rewrite-branch.md`.
- Commit.

### 1. Cluster probe, before any code (temporary resources, deleted after)
In the namespace:
- a NetworkPolicy selecting one throwaway pod (bench image, same labels / securityContext as trials): egress to `169.254.25.10/32:53` UDP/TCP and `192.168.253.151/32`, `.152/32`;
- a second pod under a policy with no egress at all.

From the first pod, check:
- the gateway answers (`/models` → 200 or 401 is enough);
- github.com, raw.githubusercontent.com, the k8s API (`$KUBERNETES_SERVICE_HOST:443`), the MLflow Service, `169.254.169.254` all time out;
- the user's MLflow via the ingress is reachable (records the accepted gap);
- a real `opencode run` against the gateway works, with no startup delay from blocked fetches (models.dev…). If there is one, find the 2.6.1 env flag that disables it and add it to `BenchOpenCode._env()`.

From the second pod: DNS fails, a local Python/R grading-like command runs.

Outcome:
- If the gateway IPs are DNAT'd in-cluster (ipBlock not matching), stop and come back with options.
- Record the results in Progress.

### 2. Tasks declare their network needs (Harbor-native)
- **Every `task.toml`, plus `bench/task_template/`:**
  - *(as done, see Progress)* `[environment] network_mode = "allowlist"`: the agent pod; the model host is added per run by `bench job`;
  - `[verifier.environment]` with `workdir` + `network_mode = "no-network"` and no `docker_image`: the verifier pod.
- `bench task sync` writes or checks these fields like `docker_image`.
- `tests/test_task_format.py`: every task carries them.
- `tests/test_harbor_contract.py` pins Harbor's resolution for a static sandbox:
  - agent env = allowlist with exactly the run's hosts, baseline = phase;
  - separate verifier = no-network;
  - `harbor run -a oracle` = the same, with the host coming from the environment.

### 3. `bench job` adds the model host per run
`bench/jobgen.py` sets `environment.extra_allowed_hosts` and `agents[].extra_allowed_hosts` to `[model_host(agent, model)]` (environment level added in step 2):
- the host of `OPENCODE_ONYXIA_BASE_URL` (or `OPENCODE_CUSTOM_BASE_URL` for `custom/…`);
- for claude, the host of `ANTHROPIC_BASE_URL`, else `api.anthropic.com`.

A missing URL is a clear error. This also skips Harbor's "could not determine inference endpoint" path. The Argo template needs no change: the orchestrator already has the env. Tests in `test_jobgen` / `test_harbor_pipeline` (config completeness).

### 4. The k8s sandbox enforces it (`bench/sandbox_k8s.py`)
- **`capabilities()`:** `disable_internet`, `network_allowlist`, `network_allowlist_hostnames`, `_ipv4_addresses`, `_ipv4_cidrs`; no wildcard, no IPv6, not dynamic.
- **`start()`, for a non-public `self.network_policy`:** `kubectl_apply` a NetworkPolicy named like the Job, **before** the Job, so no pod ever runs open.
  - podSelector `batch.kubernetes.io/job-name=<job>`; same labels as the Job (campaign cleanup);
  - `policyTypes: [Ingress, Egress]`, no ingress rule;
  - egress:
    - for allowlist: DNS, i.e. the `/etc/resolv.conf` nameservers as /32 + a kube-dns selector, port 53 UDP/TCP;
    - plus each allowed host resolved to IPv4 /32 at start (`getaddrinfo`, logged), with IP literals / CIDRs as given;
    - for no-network: nothing.
  - After the Job is created, patch `ownerReferences` → the Job, so the TTL garbage-collects it. `stop()` also deletes it (`--ignore-not-found`). Public policy: unchanged, no NetworkPolicy.
- **Fail closed.**
  - If applying the policy fails, the trial errors and no pod starts.
  - Once per process, on the first restricted agent pod, a TCP connect to `$KUBERNETES_SERVICE_HOST:443` must fail within 3 s. Otherwise raise a new no-retry error (in `BENCH_ERROR_POLICY`), so the breaker stops the job.
- **`preflight()` rights:** add create/patch/delete networkpolicies.
- **Argo and RBAC:** `argo/rbac.yaml` gets `networking.k8s.io/networkpolicies` (create, get, list, patch, delete). The Argo `onExit` deletes `jobs,networkpolicies` by `bench/campaign`.
- **Tests** (`tests/test_harbor_sandbox_k8s.py`, fake kubectl):
  - policy manifests for allowlist / no-network / public;
  - policy applied before the Job;
  - owner patch, deletion;
  - apply failure → no Job;
  - self-check failure → error.

### 5. Local sandbox
`bench/sandbox_local.py` declares the same capabilities, so tasks still run locally, but doesn't isolate. It logs one warning per process. The README says the local sandbox is dev-only and not isolated; this is a documented deviation from Harbor's "enforce or reject".

### 6. Deny `websearch` in C0
- `configs/c0_bare/opencode.json`: `"websearch": "deny"`, next to `webfetch`. Every rung inherits it: `guardrails` only overrides top-level `webfetch`.
- Claude already denies `WebSearch` (`bench/layers.py` `render_claude`).
- Test: each rung's rendered opencode config denies `websearch`.

### 7. Stop hangs on background jobs (opencode)
**New `bench/opencode_watch.py`** (stdlib only). It is uploaded to the agent pod at setup, with the rendered config, and wraps `opencode run` in `BenchOpenCode._argv` / `run()`:
- starts opencode in its own session, stdin `/dev/null`, stderr to the same file as today, and relays stdout lines (the existing `| tee` stays);
- once a `step_finish` with `reason: "stop"` is followed by `idle_stop_sec` (agent kwarg, default 60; 0 = off) with no new event while opencode still runs:
  - send SIGINT; after 10 s, SIGTERM then SIGKILL;
  - kill the process group (leftover background jobs);
  - exit 0, and write `bench-idle-stop.json` (seconds waited, signal);
- `_BenchAgent.run` records `idle_stopped` in `bench-agent.json`, and ingest adds it to the trial's metrics.

**Tests:**
- fake opencode that prints a stop, then waits on a `sleep` child → returns fast, ok, marker set;
- fake that emits another step within the grace → not stopped;
- a real-CLI test (local opencode 2.x + `tests/fake_llm.py` scripting a background shell call), skipped if opencode is absent.

### 8. Docs
- **`README.md`**, sandbox onyxia-k8s section:
  - what each pod can reach;
  - the accepted shared-ingress gap;
  - package indexes are closed (t04/t05/t26);
  - the local sandbox isn't isolated;
  - "Prochaines étapes" updated.
- **`argo/README.md`:** rights and cleanup.
- **`docs/harbor-rebaseline-report.md`:** fix "Reproduire", where `scripts/harness_parity.py` and `PYTHONPATH=.` are gone.

### 9. Push and validate on the cluster
- **Push;** re-apply `argo/rbac.yaml` and `argo/harbor-workflowtemplate.yaml`.
- **Oracle / nop job over all 21 tasks on the k8s sandbox from the dev pod** (no LLM): rewards match `tests/test_oracles.py` thresholds, so graders work with a no-network verifier. Check that a NetworkPolicy existed per pod and that none is left.
- **Argo check campaign** (t03 + t10, C0/C4, 1 seed, mlflow on): t03 C0 is where agents went online.
  - Check: all valid; network attempts in transcripts fail (no GitHub content, no Service reached); policies created and cleaned; no hang; no websearch `agent_error`.

### 10. Campaign
- **Four Argo workflows,** with `repo_ref` pinned to the validated sha:
  - `-p suite=context -p configs=C0,C4 -p seeds=5 -p workers=4`;
  - experiment `harbor-rebaseline-2`, run names `rebaseline2-<model>`;
  - submitted 2 at a time with `kubectl create` (no argo CLI here).
- **While they run, watch:** breaker, `result`, leftover pods / policies.

### 11. Results
- **Commit runs:** download each parent run's `summary.json` / `report.md` from MLflow into `runs/rebaseline2-<model>/` and commit them.
- **Network audit of the job archives:**
  - every outbound attempt and its outcome;
  - grader / GitHub reads, expected 0;
  - idle stops; websearch.
- **New section in `docs/harbor-rebaseline-report.md`,** "série 2.6.1, réseau fermé":
  - per model: C0 / C4 / paired delta, reliability, cost;
  - compared with the 1.18.29 series and the `-oc261` run;
  - tables from `scripts/rebaseline_report.py`.
- **README:** replace the deltas table and its "measured on opencode 1.x" caveat.
- **Wrap-up:** memory, push. The merge into `main` stays a separate decision.

## Critical files
- **Code:**
  - `bench/sandbox_k8s.py`, `bench/sandbox_local.py`, `bench/jobgen.py`, `bench/agents.py`;
  - new `bench/opencode_watch.py`;
  - `bench/ingest.py` (`idle_stopped` metric);
  - `bench/cli.py` / task sync code (network fields).
- **Config and cluster:**
  - `configs/c0_bare/opencode.json`;
  - 21 × `tasks/*/task.toml`, `bench/task_template/task.toml`;
  - `argo/rbac.yaml`, `argo/harbor-workflowtemplate.yaml` (onExit).
- **Tests:** `tests/test_harbor_sandbox_k8s.py`, `test_task_format.py`, `test_harbor_contract.py`, `test_harbor_agents.py`, `test_layers.py`, `test_harbor_pipeline.py`.
- **Docs:** `README.md`, `argo/README.md`, `docs/harbor-rebaseline-report.md`, new `docs/harbor-network-rebaseline-plan.md`.
- **Reused:**
  - `kubectl_apply`, `_delete_job`, `sanitize_label`, labels (`sandbox_k8s.py`);
  - `agent_keys` / `ALLOWED_AGENT_KEYS` (`jobgen.py`);
  - `render_opencode` (`layers.py`), `tests/fake_llm.py`, the fake-kubectl harness;
  - `scripts/rebaseline_report.py`;
  - Harbor: `resolve_trial_network_plan`, `NetworkPolicy`, `EnvironmentCapabilities`, `extra_allowed_hosts`.

## Verification
- **Local:** `uv run pytest -q -p no:cacheprovider --deselect tests/test_tasks.py::test_t07_frontmatter_and_layer_template_ignored`, and ruff stays at 30.
  - Fake kubectl: the manifests, and their order (policy before the Job).
  - `bench task sync --check` is clean.
  - The local pipeline (`test_harbor_pipeline.py`) still gives 6/6 valid.
- **Cluster** (step 1 probe, step 9 checks):
  - the gateway is reachable from the agent pod;
  - GitHub / internet / k8s API / Services / metadata are blocked;
  - verifier pods have no egress, and graders still match the oracle thresholds;
  - no NetworkPolicy or pod is left after a job;
  - the per-process self-check passes.
- **Campaign:** 4 runs; valid share ≥ phase 6; zero grader/GitHub reads in the audit; no 2,400 s background hangs; no websearch exits.

## Cluster actions this plan includes (approved with the plan)
1. **Push** `feat/harbor-rewrite` (several times).
2. **Step 1 probe:** 2 temporary pods + 2 NetworkPolicies in the namespace, deleted afterwards.
3. **Re-apply** `argo/rbac.yaml` (adds NetworkPolicy rights) and the WorkflowTemplate.
4. **Run:**
   - an oracle/nop job from the dev pod;
   - one Argo check campaign;
   - four Argo campaigns on the self-hosted models (no spend; about 2 h at 2 in parallel).

No merge into `main`, and nothing on other namespaces.

## Progress
- [x] Step 0 — plan committed (2026-12-18)
- [x] Step 1 — cluster probe (NetworkPolicy by IP, gateway reachable, rest blocked, opencode startup) (2026-12-18)
- [x] Step 2 — tasks declare their network (`[environment] allowlist` + `[verifier.environment]` no-network) (2026-12-18)
- [x] Step 3 — `bench job` adds the model host (`agents[].extra_allowed_hosts`) (2026-12-18)
- [x] Step 4 — k8s sandbox enforces it (per-trial NetworkPolicy, fail closed, rbac, Argo cleanup) (2026-12-18)
- [x] Step 5 — local sandbox declares the capabilities (not isolated, warned) (2026-12-18)
- [x] Step 6 — `websearch` denied in C0 (2026-12-18)
- [x] Step 7 — background-job hangs stopped (`bench/opencode_watch.py`) (2026-12-18)
- [x] Step 8 — docs (2026-12-18)
- [x] Step 9 — push, re-apply, oracle job + Argo check campaign (2026-12-18)
- [ ] Step 10 — campaign (4 models, context, C0/C4, 5 seeds): `rebaseline3-*`, experiment `harbor-rebaseline-3`; 3 of 4 models done (2026-12-21)
- [ ] Step 11 — results (runs, network audit, report, README): report written for 3 models; qwen3-8-27b and README left (2026-12-21)

### Notes

**2026-12-18, step 1 (probe).** Two throwaway pods on the trial image (same pod settings as trials),
each behind its own NetworkPolicy created before it; both deleted afterwards, nothing left.
- Pod A, egress = `169.254.25.10/32` port 53 UDP/TCP + `192.168.253.151/32`, `.152/32`:
  - DNS works; the gateway answers (`/api/models` without key → 401). So the gateway IPs are not
    DNAT'd in-cluster: ipBlock matches, the plan holds.
  - Blocked (5 s connect timeout): github.com, raw.githubusercontent.com, pypi.org, the k8s API
    (`10.233.0.1:443`), the MLflow Service, `mlflow-db:5432`, `169.254.169.254`.
  - Reachable, as accepted: the user's MLflow through the shared ingress (401).
  - A real `opencode run` (2.6.1, C0 config, qwen4-35b-moe), twice, fresh data dir: rc 0, first
    event after 2.4–2.8 s, total 2.5–3.7 s, empty stderr. No blocked fetch delays startup, so no
    extra env flag.
- Pod B, no egress at all: no DNS, every address above blocked; Python (pandas, sklearn) and R run.

**2026-12-18, order of steps.** Harbor refuses a `no-network` / `allowlist` task in a sandbox that
doesn't declare those capabilities, and the local pipeline tests run the real tasks. So steps 3, 4
and 5 (job, k8s sandbox, local sandbox) land before step 2 (tasks); each commit keeps the suite
green.

**2026-12-18, step 3.** `jobgen.model_host(agent, model, environ)` reads the agent's base URL
(`OPENCODE_ONYXIA_BASE_URL`, `OPENCODE_CUSTOM_BASE_URL` for `custom/…`, claude:
`ANTHROPIC_BASE_URL` else `api.anthropic.com`) with Harbor's own `inference_endpoint_host`, and
`build_jobs` puts it in every agent's `extra_allowed_hosts`. Missing or not http(s) → `ValueError`,
turned into a clean `bench job` exit before any file is written. `build_jobs(environ=…)` for
tests. While tasks are still public, Harbor logs that the run's hosts are ignored.

**2026-12-18, step 4.** `bench/sandbox_k8s.py`:
- **Capabilities:** `disable_internet`, `network_allowlist`, hostnames, IPv4 addresses and IPv4 CIDRs.
  Harbor refuses a wildcard (tested).
- **Policy built from `self.network_policy`:** Harbor's static inference, i.e. the broadest of the
  task baseline and the agent phase.
  - One NetworkPolicy per trial, named like the Job, selecting the controller's `job-name` label.
  - No ingress.
  - Egress for `allowlist`: the IPv4 `/etc/resolv.conf` nameservers as /32, plus a kube-dns selector,
    on port 53; then the allowed hosts resolved at start (logged), IP literals and CIDRs as given,
    on all ports.
  - Egress for `no-network`: empty.
- **Start order:**
  1. the policy is applied before the Job;
  2. the Job is applied with `-o json`, which returns its uid;
  3. the policy is re-applied with `ownerReferences` pointing to the Job.
- **Failures:**
  - a policy that can't be created → `EnvironmentStartTimeoutError`, and no Job;
  - a Job that can't be created → the policy is deleted;
  - `stop()` deletes the policy as well.
- **Self-check:** once per process, in the first restricted pod, `NETWORK_PROBE` (bash `/dev/tcp`
  to `$KUBERNETES_SERVICE_HOST`, 3 s) must print `FERME`. Otherwise:
  - the trial stops, and every later `start()` in the process raises `BenchNetworkNotEnforcedError`;
  - that error is no-retry and no-grade (`BENCH_ERROR_POLICY`), with status `error`.
- **Preflight:** also checks get/create/patch/delete networkpolicies.
- `argo/rbac.yaml` grants them; the Argo `onExit` deletes `jobs,networkpolicies` by campaign.
- A method named `_network_policy` would have collided with `BaseEnvironment`'s attribute of the same
  name, hence `_k8s_network_policy`.

**2026-12-18, step 5.** `bench/sandbox_local.py` declares the same network capabilities as
onyxia-k8s and filters nothing. Its first restricted `start()` in a process logs one warning ("réseau
NON filtré … mise au point seulement"). The module docstring records this deliberate deviation from
Harbor's "enforce or reject": it is a debugging sandbox, not a measuring one.

**2026-12-18, step 2: the planned layout doesn't work, and was changed.**
- **The plan.** `[environment] no-network` + `[agent] allowlist`.
- **Why it fails.** For a sandbox without `dynamic_network_policy` (ours: one NetworkPolicy fixed at
  start), Harbor requires:
  - the agent phase to equal the agent environment's baseline (`Trial._validate_network_plan`);
  - a separate verifier's phase to equal its own baseline.

  The planned layout made `harbor run` fail, as the local oracle test showed. Harbor's own warning
  says it: for static sandboxes, use `--allow-environment-host`.
- **Layout adopted**, written and checked by `bench task sync`, also in `bench/task_template/`:
  - `[environment] network_mode = "allowlist"`: the agent pod. `bench job` puts the model host in
    `environment.extra_allowed_hosts` and also in `agents[].extra_allowed_hosts` (same host,
    deduplicated; it also skips Harbor's search for an inference endpoint our agents don't expose).
  - `[verifier.environment]` with `workdir` and `network_mode = "no-network"` only.
- **Why `[verifier.environment]` has no image.** Without `docker_image`, Harbor:
  - keeps the task's image and `environment/` directory;
  - uploads the tests, with nothing bundled (`resolve_verifier_environment_definition`);
  - does **not** merge the job's environment hosts into it (`_verifier_inherits_task_environment`).

  So the verifier pod stays closed. Its other fields keep harmless defaults (no cpus/memory).
- **Tests:**
  - `test_task_format` pins the layout and the sync drift;
  - `test_harbor_contract` pins the verifier definition, the trial network plan (also with
    `-a oracle`) and the phase = baseline rule.
  - The local pipeline and the oracle `harbor run` pass with the restricted tasks.

**2026-12-18, step 6.** `configs/c0_bare/opencode.json` now sets `"websearch": "deny"` next to
`webfetch`. `test_layers.py::test_web_tools_are_denied_on_every_rung` renders each rung (C0…C4):
`websearch` is `deny` everywhere, and `webfetch` stays `deny` or (C4 guardrails) `ask`.

**2026-12-18, step 7: the rule and the default changed from the plan, for reasons found in the data.**
- **What the data showed.** Measured on the 50 transcripts of `rebaseline-deepseek-4-1-flash-oc261`
  and on the local opencode 2.5.1 with `tests/fake_llm.py`:
  - After a turn ends (`step_finish` `stop`), opencode 2.x emits **`background_wait`**, which lists
    the jobs it waits on (`jobs: [{id, kind, title}]`, `kind` = `shell` or `subagent`).
  - 17 waits in the 50 trials: 15 on a sub-agent, after which the main session **resumed** 3 to
    60 s later; one on shell + sub-agent, resumed after 46 s; and the hang (`t03…oGSB5ce`), a wait
    on a single `shell` (`mlflow server`) with no event until the 2,400 s timeout.
  - When a background `shell` ends, opencode tells the model (`<background-result kind="shell"
    …>`), and the model resumes. The tool says so: "You will be notified when it completes".
  - opencode runs each background job in **its own session**, and stops them itself on SIGINT or
    SIGTERM (verified: no `sleep` left).
- **Consequences:**
  - **The planned rule would cut legitimate work.** It was "`stop` + 60 s without events", which
    would interrupt sub-agents and short background jobs.
  - **Rule used:** the last event is a `background_wait` whose jobs are **all `shell`**, followed
    by `idle_stop_sec` without events. An unknown kind never triggers a stop.
  - **Default 300 s, not 60:** a background job of a few minutes can finish and the model resume.
    The hang now costs about stop + 300 s instead of 2,400 s, and `idle_stop_s` lets the report
    subtract it from `agent_s`.
- **How it is built:**
  - `bench/opencode_watch.py` (stdlib) is uploaded to `/tmp/bench-opencode-watch.py` at configure;
    python3 is required, and checked.
  - It wraps `opencode run` and relays stdout line by line (the `| tee` stays downstream).
  - opencode stays in the watcher's process group, so the sandbox kills still reach it, and
    external signals are forwarded to it.
  - Stop sequence: SIGINT, then SIGTERM after 10 s, then SIGKILL after 5 s more. It exits 0 and
    writes `bench-idle-stop.json` (`idle_s`, `jobs`, `signal`, `opencode_rc`).
  - `bench-agent.json` gets `idle_stop_sec`, `idle_stopped` and `idle_stop`; ingest adds the
    metrics `idle_stopped` (0/1) and `idle_stop_s`.
  - `idle_stop_sec=0` runs opencode without the wrapper.
- **Tests:**
  - `tests/test_opencode_watch.py`: event rule, stop, sub-agent left alone, activity resets the
    grace, 0, SIGKILL path, external signal;
  - `test_harbor_agents.py`: fake opencode on the local sandbox, the bare variant, and a
    **real-CLI** test (local opencode + fake LLM, background `sleep 617` → stopped, job gone);
  - `test_harbor_ingest.py`: the metrics.

**2026-12-18, step 9 (first half, run early from the dev pod with the local code, before the push).**
The oracle/nop jobs ran first because they test assumptions the docs and the campaign depend on.
- **Oracle**, 9 tasks with a solution, k8s, closed network: 9/9 at 1.0. Every agent pod's policy
  was gateway-only (192.168.253.151/.152), and nothing was left in the namespace.
- **Finding 1: graders needed PyPI.** In the 2.6.1 run, 5 of the 10 t18 agents made a real project
  (`pyproject.toml`). The grader runs those with `uv run --project`, which builds a venv from PyPI.
  In the closed verifier uv timed out, and `tests_pass` + `script_reexecutes` failed: a regrade of
  the 50 trials of `rebaseline-deepseek-4-1-flash-oc261` on k8s gave 45 identical rewards and these
  5 t18 at 0.6 instead of 1.0 (or 0.67).
  - **Fix** (`bench/core/grading.py`): uv runs offline (`UV_OFFLINE=1`). A project env that
    uv's cache can't build falls back to the image interpreter (which carries the tasks'
    libraries), with `src/` on PYTHONPATH; the detail note says "projet hors ligne".
  - **After the fix:** the same regrade gave **50/50 identical rewards** (174 s).
  - **Not touched:** R. `testthat` in a renv project may try CRAN, which only concerns t05/t26,
    not in this campaign: to settle with the per-task `allowed_hosts` decision.
- **Finding 2: regrading old jobs.** `harbor job regrade` of a job recorded before `c11b900`
  (artifacts in `task.toml`, not in the job) restores no workspace: its trials record
  `artifacts: []`, and today's tasks declare none.
  - **Workaround used:** write `JOB_ARTIFACTS` into each trial's `config.json` in a copy of the job.
  - Jobs from `c11b900` on are not affected.
- **Finding 3: a new pod can start before its policy holds.** A t11 nop trial (image already on
  the node, pod ready at once) saw the k8s API **open** at its first probe, so the check raised
  `BenchNetworkNotEnforcedError`. Fail-closed worked: no trial ran, nothing was left.
  - **Fix:** the check runs in **every** restricted pod (not once per process), before anything
    runs in it, and re-probes every 1 s for up to 30 s until it is closed. The probe timeout drops
    from 3 to 2 s.
  - **Effect:** a closed pod costs one 2 s probe; Calico's delay is absorbed instead of letting
    an agent start inside it.
- **Nop**, all 21 tasks (two configs: t11 imposes its vision model), k8s: 21/21 without exception,
  every reward under its ceiling, every pod closed at its first probe, nothing left.

**2026-12-18, step 8.**
- **README:**
  - in "Le sandbox onyxia-k8s": network by pod, fail closed with the per-pod check, closed package
    indexes (t04/t05/t26), the **accepted shared-ingress gap** (decision of 2026-12-18), and
    NetworkPolicy cleanup;
  - the local sandbox doesn't filter;
  - the opencode 2.x sections on `websearch` and background jobs (watchdog);
  - offline grading;
  - regrading on the cluster, and of jobs from before `c11b900`;
  - Argo rights;
  - "Prochaines étapes": per-task indexes, closing the ingress.
- **`argo/README.md`:** a NetworkPolicy per pod, rights, `onExit` cleanup.
- **Report:** "Reproduire" no longer uses `PYTHONPATH=.`. The parity table can be rebuilt with
  `git show 4f65548^:scripts/harness_parity.py` (tested).

**2026-12-18, step 9 (second half).**
- **Setup:**
  - `8191d55` was pushed;
  - `argo/rbac.yaml` was re-applied (networkpolicies create/get/list/patch/delete; still no Secrets);
  - `argo/harbor-workflowtemplate.yaml` was re-applied (`onExit` deletes jobs and networkpolicies);
  - campaign `phase8-check-6plh2`: t03 + t10, C0/C4, 1 seed, `qwen4-35b-moe`, experiment
    `harbor-phase8-check`. It succeeded in 19 min.
- **Network:**
  - 7 policies (4 agent: DNS 169.254.25.10 + kube-dns + 192.168.253.151/.152; 3 verifier: no
    egress); all `Ingress`+`Egress`, attached to their Job, none left.
  - Audit (`scripts/network_audit.py`, new): the k8s API, the namespace Services, S3 and PyPI all
    failed (timeouts). The only answers came from the shared ingress (404 on
    `mlflow.lab.sspcloud.fr`, the accepted gap). No GitHub attempt; 3 commands refused by the C4
    permissions.
- **Watchdog in production:** t03 C4 started `uv run mlflow server` in the background and ended
  its turn at 712 s; it was stopped at +300 s (SIGINT, opencode rc 130). Outcome `ok`, combined
  1.0, `agent_s` 1022 s instead of a 2,400 s timeout.
- **3/4 valid.** t03 C0 was OOMKilled at 11 min (8 GiB cap): the agent started `mlflow server`
  four times (only one `pkill`) and then trained. These are its own processes (~1 GiB per server,
  see the report), not opencode. Status `oom`, excluded.
  - Possibly more frequent now that the namespace MLflow is out of reach: watch it in the campaign.
- **Leak checks:** no Secret, no key in pod specs (env: git identity only, SA `default`). The key
  appears in none of the 169 archive files. No websearch exit.
- `scripts/rebaseline_report.py`: the reliability table gains `agent_error` and "arrêts sur
  attente d'un shell" (shown as "non mesuré" for runs from before the watchdog).

**2026-12-18, step 10, first attempt (abandoned).** Workflows `rebaseline2-*` at `8191d55`, experiment
`harbor-rebaseline-2`: deepseek succeeded (47 min); gemma4 and qwen3-8-27b were stopped. The agents
could still reach the whole shared ingress, and one of them went after the platform's Keycloak.
Hence the model proxy (`docs/harbor-gateway-proxy-plan.md`): the agent pod reaches only DNS and the
proxy. These runs count nowhere and were not committed.

**2026-12-21, steps 10–11.**
- **Before the campaign** (`ca98f1f`): the pre-check also sends a one-token completion through the
  proxy (a model listed but not served stops the run, as `qwen3-vl` did); R tests of a workspace laid
  out as a package run `testthat::test_local`; the re-execution copy skips git lock files.
- **Campaign:** four workflows `rebaseline3-<model>` (`repo_ref` = `ca98f1f`, experiment
  `harbor-rebaseline-3`), two at a time. The first three models: 150/150 valid trials, no OOM, no never-ran; qwen3-8-27b was still running when the report was written.
- **Results** in `docs/harbor-rebaseline-report.md`, section "Série 2.6.1, réseau fermé
  (mandataire)", and `runs/rebaseline3-*/`.
- **Network:** the full proxy log of each run holds only the two API paths, 404s on every other
  path (attempts to use the proxy as an HTTP proxy or with forged `Host` headers) and no relay line.
  Audit: 0 credentials, 0 admin calls, the real key in no archive file.
- **Deviation:** the plan said to stop a workflow at once on any relay or proxy abuse. The deepseek
  run was not stopped: its forward-proxy attempt was refused (404), seen about 15 minutes late (the
  live alert filter buffered its input, fixed during the campaign), and the run was nearly done.
