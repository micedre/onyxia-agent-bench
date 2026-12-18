"""Workflow Argo (argo/harbor-workflowtemplate.yaml) : coherence des manifestes avec le banc, et
garde-fous du script de l'orchestrateur executes pour de vrai (git/uv simules : une valeur
refusee arrete tout avant le moindre appel). Aucun cluster ici : cf. argo/README.md."""
import json
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from bench.sandbox_k8s import APP_VALUE, DEFAULT_POD_IMAGE, LABEL_APP, LABEL_CAMPAIGN

REPO = Path(__file__).resolve().parent.parent
TEMPLATE_TEXT = (REPO / "argo/harbor-workflowtemplate.yaml").read_text(encoding="utf-8")
TEMPLATE = yaml.safe_load(TEMPLATE_TEXT)
RBAC = list(yaml.safe_load_all((REPO / "argo/rbac.yaml").read_text(encoding="utf-8")))
PARAMS = {p["name"]: p for p in TEMPLATE["spec"]["arguments"]["parameters"]}
BENCH = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "benchmark")
CLEANUP = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "cleanup")
SOURCE = BENCH["script"]["source"]


def _env(template) -> dict:
    block = template.get("script") or template.get("container")
    return {e["name"]: e["value"] for e in block["env"]}


# ------------------------------------------------------------------ manifestes


def test_every_parameter_reference_is_declared_and_used():
    used = set(re.findall(r"\{\{workflow\.parameters\.([a-z_]+)\}\}", TEMPLATE_TEXT))
    assert used <= set(PARAMS), used - set(PARAMS)
    assert set(PARAMS) - used == set(), f"parametres declares mais inutilises : {set(PARAMS) - used}"


def test_resource_quantities_are_valid_before_substitution():
    """Argo valide les quantites AVANT de substituer les parametres (erreur reelle constatee :
    "quantities must match the regular expression") : aucun `{{...}}` dans `resources` ni dans un
    `sizeLimit` ; les parametres cpu/memory/scratch_size passent par podSpecPatch."""
    block = BENCH["script"]
    quantities = [*block["resources"]["requests"].values(), *block["resources"]["limits"].values(),
                  *(v["emptyDir"]["sizeLimit"] for v in BENCH["volumes"])]
    qty = re.compile(r"^([+-]?[0-9.]+)([eEinumkKMGTP]*[-+]?[0-9]*)$")      # regle de validation d'Argo
    for q in quantities:
        assert qty.match(str(q)), q
    patch = BENCH["podSpecPatch"]
    for name, value in {"cpu": "2", "memory": "6Gi", "scratch_size": "30Gi"}.items():
        patch = patch.replace(f"{{{{workflow.parameters.{name}}}}}", value)
    assert "{{" not in patch
    spec = json.loads(patch)
    c = spec["containers"][0]
    assert c["name"] == "main" and c["resources"]["requests"] == {
        "cpu": "2", "memory": "6Gi", "ephemeral-storage": "30Gi"}
    assert spec["volumes"][0] == {"name": "scratch", "emptyDir": {"sizeLimit": "30Gi"}}
    assert spec["volumes"][0]["name"] == BENCH["volumes"][0]["name"]


def test_script_never_interpolates_parameters():
    """Les parametres passent par l'environnement : `{{...}}` dans le source shell permettrait a
    une valeur de parametre d'etre interpretee comme du shell."""
    assert "{{" not in SOURCE
    params_in_env = {v.removeprefix("{{workflow.parameters.").removesuffix("}}")
                     for v in _env(BENCH).values() if v.startswith("{{workflow.parameters.")}
    assert params_in_env == set(PARAMS) - {"image", "cpu", "memory", "scratch_size"}


def test_defaults_follow_the_bench():
    assert PARAMS["image"]["value"] == DEFAULT_POD_IMAGE
    assert PARAMS["configs"]["value"] == "C0,C4" and PARAMS["suite"]["value"] == "context"
    assert PARAMS["agent"]["enum"] == ["opencode", "claude"]
    assert set(PARAMS["suite"]["enum"]) == {"context", "model", "candidate", "all"}
    assert _env(BENCH)["HARBOR_TELEMETRY"] == "off"


def test_workflow_runs_as_the_argo_executor_service_account():
    """Le service Argo d'Onyxia ne donne `workflowtaskresults` (necessaire a l'executor dans chaque
    pod de workflow) qu'a `argo-workflows`, et un admin de namespace ne peut pas l'accorder a un
    autre SA. Le workflow doit donc tourner sous ce SA, et rbac.yaml lui ajouter NOS droits."""
    assert TEMPLATE["spec"]["serviceAccountName"] == "argo-workflows"
    assert not any(d["kind"] == "ServiceAccount" for d in RBAC)    # on n'en cree pas


def test_rbac_covers_what_the_sandbox_calls_and_binds_the_template_sa():
    role = next(d for d in RBAC if d["kind"] == "Role")
    binding = next(d for d in RBAC if d["kind"] == "RoleBinding")
    assert binding["subjects"][0]["kind"] == "ServiceAccount"
    assert binding["subjects"][0]["name"] == TEMPLATE["spec"]["serviceAccountName"]
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["subjects"][0]["namespace"] == "__NAMESPACE__"   # remplace par sed, cf. l'en-tete
    can = {(g, r): set(rule["verbs"]) for rule in role["rules"]
           for g in rule["apiGroups"] for r in rule["resources"]}
    assert {"create", "get", "list", "watch", "delete"} <= can[("batch", "jobs")]
    assert {"get", "list", "watch", "delete"} <= can[("", "pods")]
    assert "create" in can[("", "pods/exec")]
    assert {"get", "list"} <= can[("", "events")] and {"get", "list"} <= can[("", "resourcequotas")]
    # absent a dessein : un admin de namespace ne peut pas accorder ce droit (escalade refusee)
    assert ("argoproj.io", "workflowtaskresults") not in can
    # les cles de l'agent passent par l'env des exec (Harbor) : aucun Secret a creer ni a lire
    assert ("", "secrets") not in can
    # sortie reseau de chaque essai (sandbox_k8s) : creee, rattachee au Job (patch), supprimee
    assert {"create", "get", "patch", "delete"} <= can[("networking.k8s.io", "networkpolicies")]
    assert not any("*" in rule["verbs"] or "*" in rule["resources"] for rule in role["rules"])


def test_cleanup_targets_only_this_campaign():
    cmd = CLEANUP["container"]["args"][0]
    assert f"{LABEL_APP}={APP_VALUE},{LABEL_CAMPAIGN}=$label" in cmd
    # les NetworkPolicies des essais partent avec leurs Jobs (ownerReferences) ; au cas ou, aussi
    assert "delete jobs,networkpolicies " in cmd and "secrets" not in cmd
    assert TEMPLATE["spec"]["onExit"] == "cleanup"


# ------------------------------------------------------------------ garde-fous du script

FAKE = "#!/bin/bash\necho \"--- $(basename \"$0\") $*\" >> \"$TRACE\"\nexit 0\n"

BASE_ENV = {
    "AGENT": "opencode", "MODEL": "", "SUITE": "context", "TASKS": "", "CONFIGS": "C0,C4",
    "SEEDS": "5", "WORKERS": "4", "MAX_FAILURES": "10", "TRIAL_MEM_REQUEST": "2Gi",
    "TRIAL_MEMORY_MB": "", "TRIAL_CPU_REQUEST": "500m", "TRIAL_CPUS": "",
    "TRIAL_IMAGE": "", "EXPERIMENT": "exp", "RUN_NAME": "", "MLFLOW": "true",
    "REPO_URL": "https://github.com/micedre/onyxia-agent-bench", "REPO_REF": "main",
    "SECRET_NAME": "onyxia-agent-bench", "WORKFLOW_NAME": "onyxia-agent-bench-abcde",
    "NAMESPACE": "ns", "MLFLOW_TRACKING_URI": "http://mlflow.example",
}


@pytest.fixture
def run_script(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("git", "uv"):
        p = bindir / name
        p.write_text(FAKE)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    script = SOURCE.replace("/work", str(tmp_path / "work")).replace(
        "/tmp/result", str(tmp_path / "result"))
    (tmp_path / "script.sh").write_text(script)

    def _run(**overrides):
        env = {**BASE_ENV, **overrides}
        env.update({"PATH": f"{bindir}:/usr/bin:/bin", "TRACE": str(tmp_path / "trace"),
                    "HOME": str(tmp_path)})
        env = {k: v for k, v in env.items() if v is not None}
        r = subprocess.run(["bash", str(tmp_path / "script.sh")], env=env, capture_output=True,
                           text=True, cwd=tmp_path, check=False)
        trace = (tmp_path / "trace").read_text() if (tmp_path / "trace").exists() else ""
        return r, trace, tmp_path
    return _run


@pytest.mark.parametrize("overrides, needle", [
    ({"AGENT": "gpt"}, "agent 'gpt' invalide"),
    ({"SUITE": "tout"}, "suite 'tout' invalide"),
    ({"MLFLOW": "yes"}, "mlflow 'yes' invalide"),
    ({"SEEDS": "0"}, "seeds"), ({"SEEDS": "abc"}, "seeds"), ({"WORKERS": "-1"}, "workers"),
    ({"MAX_FAILURES": "x"}, "max_consecutive_failures"),
    ({"TRIAL_MEMORY_MB": "8Gi"}, "trial_memory_mb"), ({"TRIAL_MEMORY_MB": "0"}, "trial_memory_mb"),
    ({"TRIAL_CPUS": "500m"}, "trial_cpus"), ({"TRIAL_CPUS": "2;id"}, "trial_cpus"),
    ({"TRIAL_CPU_REQUEST": "1;id"}, "trial_cpu_request"),
    ({"TRIAL_IMAGE": "img; id"}, "trial_image"),
    ({"CONFIGS": "C0;C9"}, "configs"), ({"CONFIGS": "C5"}, "configs"),
    ({"TASKS": "t1; rm -rf /"}, "tasks"), ({"TASKS": "a b"}, "tasks"),
    ({"REPO_URL": "http://insecure/x"}, "repo_url"), ({"REPO_URL": "https://h/x;id"}, "repo_url"),
    ({"REPO_REF": "main; id"}, "repo_ref"), ({"RUN_NAME": "a b"}, "run_name"),
    ({"RUN_NAME": "x/../y"}, "run_name"),
    ({"AGENT": "claude", "MODEL": ""}, "model est obligatoire"),
    ({"MODEL": "opus"}, "est un modele Claude mais agent=opencode"),
    ({"MODEL": "claude-opus-5-5"}, "est un modele Claude mais agent=opencode"),
    ({"AGENT": "claude", "MODEL": "onyxia/qwen3-8-27b"}, "forme provider/model"),
    ({"MLFLOW_TRACKING_URI": None}, "MLFLOW_TRACKING_URI absent"),
])
def test_bad_parameters_stop_before_anything_runs(run_script, overrides, needle):
    r, trace, tmp = run_script(**overrides)
    assert r.returncode == 1 and needle in r.stderr, r.stderr
    assert trace == ""                                          # ni git ni uv n'ont ete appeles
    assert "echec" in (tmp / "result").read_text()              # sortie `result` lisible


def test_hostile_values_never_reach_a_shell(run_script):
    r, trace, tmp = run_script(TASKS="x; touch PWNED")
    assert r.returncode == 1 and not (tmp / "PWNED").exists() and trace == ""


@pytest.mark.parametrize("cpus, memory_mb, expected", [
    ("", "", []),
    ("1.5", "12288", ["--override-cpus 1.5", "--override-memory-mb 12288"]),
])
def test_trial_resources_reach_bench_job(run_script, cpus, memory_mb, expected):
    """Planchers toujours passes ; plafonds (overrides Harbor) seulement s'ils sont donnes :
    sinon, `cpus`/`memory_mb` de la tache ou les valeurs par defaut du sandbox."""
    _, trace, _ = run_script(TRIAL_CPUS=cpus, TRIAL_MEMORY_MB=memory_mb, MLFLOW="false")
    (job,) = [line for line in trace.splitlines() if " -m bench job " in line]
    assert "--mem-request 2Gi --cpu-request 500m" in job
    assert all(e in job for e in expected) and (expected or "--override" not in job)


REFUSING_UV = """#!/bin/bash
echo "--- uv $*" >> "$TRACE"
args=" $* "
if [[ "$args" == *" -m bench job "* ]]; then
  out=$(sed -E 's/.* --out ([^ ]+).*/\\1/' <<< "$args"); mkdir -p "$out"; : > "$out/campagne.yaml"
elif [[ "$args" == *" harbor run "* ]]; then
  echo "pre-controle bench-opencode refuse (modele \\`onyxia/x\\`), aucun essai lance : HTTP 401 : cle refusee"
  exit 1
elif [[ "$args" == " run --frozen python - "* ]]; then     # bilan : le vrai script Python
  shift 3; exec python3 "$@"
fi
exit 0
"""


def test_refused_preflight_becomes_the_result(run_script):
    """`harbor run` verifie l'agent et le modele avant tout essai (bench.agents) : son refus
    arrete la campagne, et son message devient la sortie `result` du workflow."""
    _, trace, tmp = run_script(MLFLOW="false")             # cree bin/ et le script
    uv = tmp / "bin" / "uv"
    uv.write_text(REFUSING_UV)
    (tmp / "trace").unlink()
    r, trace, tmp = run_script(MLFLOW="false")
    assert r.returncode == 1, r.stderr
    assert " harbor run " in trace and " -m bench ingest " not in trace
    result = (tmp / "result").read_text()
    assert result.startswith("echec : pre-controle bench-opencode refuse") and "cle refusee" in result
