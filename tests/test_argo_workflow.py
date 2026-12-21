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

from bench.agents import PROXY_DUMMY_KEY
from bench.core.common import ROLE_AGENT
from bench.jobgen import model_proxy
from bench.sandbox_k8s import (
    APP_VALUE,
    DEFAULT_POD_IMAGE,
    LABEL_APP,
    LABEL_CAMPAIGN,
    LABEL_ROLE,
    PROXY_RELAY_HOSTS,
    RELAY_PORT,
)

REPO = Path(__file__).resolve().parent.parent
TEMPLATE_TEXT = (REPO / "argo/harbor-workflowtemplate.yaml").read_text(encoding="utf-8")
TEMPLATE = yaml.safe_load(TEMPLATE_TEXT)
RBAC = list(yaml.safe_load_all((REPO / "argo/rbac.yaml").read_text(encoding="utf-8")))
PARAMS = {p["name"]: p for p in TEMPLATE["spec"]["arguments"]["parameters"]}
BENCH = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "benchmark")
CLEANUP = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "cleanup")
CAMPAIGN = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "campaign")
PROXY = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "model-proxy")
PROXY_POLICY = next(t for t in TEMPLATE["spec"]["templates"] if t["name"] == "model-proxy-policy")
SOURCE = BENCH["script"]["source"]
PROXY_SCRIPT = PROXY["container"]["args"][0]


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
    assert params_in_env == set(PARAMS) - {"image", "cpu", "memory", "scratch_size",
                                           "proxy_image"}
    assert "{{" not in PROXY_SCRIPT       # idem pour le mandataire (ses valeurs : par l'env)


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
    # politique du mandataire de CE workflow (son label), jamais celle d'un autre
    policy = yaml.safe_load(PROXY_POLICY["resource"]["manifest"])
    assert policy["metadata"]["labels"]["bench/workflow"] == "{{workflow.name}}"
    assert '-l "bench/workflow=$WORKFLOW_NAME"' in cmd


# ------------------------------------------------------------------ mandataire du modele


def test_proxy_runs_before_the_bench_and_hands_it_its_address():
    """Politique, puis mandataire (daemon : Argo attend qu'il soit pret, l'arrete apres le
    banc), puis le banc, qui recoit son IP et le selecteur de ses pods."""
    assert TEMPLATE["spec"]["entrypoint"] == "campaign"
    steps = [[s["template"] for s in group] for group in CAMPAIGN["steps"]]
    assert steps == [["model-proxy-policy"], ["model-proxy"], ["benchmark"]]
    run = CAMPAIGN["steps"][2][0]
    assert run["arguments"]["parameters"] == [{"name": "proxy_ip",
                                               "value": "{{steps.model-proxy.ip}}"}]
    assert PROXY["daemon"] is True and PROXY["container"]["readinessProbe"]["httpGet"] == {
        "path": "/healthz", "port": 8080}
    env = _env(BENCH)
    url = env["BENCH_MODEL_PROXY_URL"].replace("{{inputs.parameters.proxy_ip}}", "10.233.1.5")
    selector = env["BENCH_MODEL_PROXY_SELECTOR"].replace("{{workflow.name}}", "wf-1")
    proxy = model_proxy(url, selector)          # ce que bench job en fera
    assert (proxy["host"], proxy["port"]) == ("10.233.1.5", 8080)
    # le selecteur designe bien le pod du mandataire : son label, plus celui qu'Argo pose
    assert proxy["selector"] == {"bench/role": "model-proxy", "workflows.argoproj.io/workflow": "wf-1"}
    assert PROXY["metadata"]["labels"]["bench/role"] == "model-proxy"


def test_proxy_policy_admits_agent_pods_and_this_workflow_only():
    policy = yaml.safe_load(PROXY_POLICY["resource"]["manifest"])
    assert PROXY_POLICY["resource"]["action"] == "create"
    assert PROXY_POLICY["resource"]["setOwnerReference"] is True
    spec = policy["spec"]
    assert spec["podSelector"]["matchLabels"] == {
        "bench/role": "model-proxy", "workflows.argoproj.io/workflow": "{{workflow.name}}"}
    (rule,) = spec["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8080},
                             {"protocol": "TCP", "port": RELAY_PORT}]
    peers = [peer["podSelector"]["matchLabels"] for peer in rule["from"]]
    # labels que le sandbox pose sur les pods agent (le verifier n'a aucun reseau)
    assert peers == [{LABEL_APP: APP_VALUE, LABEL_ROLE: ROLE_AGENT},
                     {"workflows.argoproj.io/workflow": "{{workflow.name}}"}]
    assert all("namespaceSelector" not in peer for peer in rule["from"])


def test_proxy_reads_the_key_from_the_secret_and_runs_locked_down():
    c = PROXY["container"]
    assert "envFrom" not in c and PARAMS["proxy_image"]["value"].startswith(
        "nginxinc/nginx-unprivileged:") and c["image"] == "{{workflow.parameters.proxy_image}}"
    refs = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in c["env"] if "valueFrom" in e}
    assert {r["key"] for r in refs.values()} == {
        "OPENCODE_ONYXIA_BASE_URL", "OPENCODE_ONYXIA_API_KEY",
        "OPENCODE_CUSTOM_BASE_URL", "OPENCODE_CUSTOM_API_KEY"}
    assert all(r["name"] == "{{workflow.parameters.secret_name}}" for r in refs.values())
    sc = c["securityContext"]
    assert sc["runAsNonRoot"] and sc["readOnlyRootFilesystem"] and not sc["allowPrivilegeEscalation"]
    assert sc["capabilities"] == {"drop": ["ALL"]}
    # le relais ecoute sur 443 sans root ni capacite : sysctl du pod, rien de plus
    assert PROXY["securityContext"] == {"sysctls": [
        {"name": "net.ipv4.ip_unprivileged_port_start", "value": str(RELAY_PORT)}]}
    assert {p["containerPort"] for p in c["ports"]} == {8080, RELAY_PORT}


FAKE_NGINX = '#!/bin/sh\necho "nginx $*" >> "$TRACE"\n'


def _proxy(tmp_path, resolv="search ns.svc.cluster.local\nnameserver 169.254.25.10\n", **env):
    """Lance le vrai script du mandataire, nginx simule ; renvoie (code, sortie, config)."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "nginx").write_text(FAKE_NGINX)
    (bindir / "nginx").chmod(0o755)
    work = tmp_path / "tmp"
    work.mkdir(exist_ok=True)
    (tmp_path / "resolv.conf").write_text(resolv)
    script = (PROXY_SCRIPT.replace("/tmp/", f"{work}/")
              .replace("/etc/resolv.conf", str(tmp_path / "resolv.conf")))
    r = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False,
                       env={"PATH": f"{bindir}:/usr/bin:/bin", "TRACE": str(tmp_path / "trace"),
                            "MODEL": "", **env})
    conf = work / "nginx.conf"
    return r, conf.read_text() if conf.exists() else ""


def test_proxy_relays_two_paths_with_the_real_key(tmp_path):
    r, conf = _proxy(tmp_path, ONYXIA_URL="https://llm.example.org/api/",
                     ONYXIA_KEY="sk-real_key.0123+/=")
    assert r.returncode == 0, r.stderr
    assert "sk-real_key" not in r.stdout + r.stderr           # la cle n'est jamais affichee
    assert "proxy_pass https://llm.example.org/api/models;" in conf
    assert "proxy_pass https://llm.example.org/api/chat/completions;" in conf
    assert 'proxy_set_header Authorization "Bearer sk-real_key.0123+/=";' in conf
    assert "proxy_set_header Host llm.example.org;" in conf          # amont fixe
    assert "proxy_ssl_verify on;" in conf and "proxy_ssl_name llm.example.org;" in conf
    for header in ("X-API-Key", "Cookie"):
        assert f'proxy_set_header {header} "";' in conf
    assert "location = /v1/models { limit_except GET" in conf
    assert "location = /v1/chat/completions { limit_except POST" in conf
    assert "location / { return 404; }" in conf                 # tout le reste : rien relaye
    assert conf[:conf.index("stream {")].count("proxy_pass") == 2    # API : deux chemins
    assert "$time_iso8601 $remote_addr" in conf                 # variables nginx intactes
    trace = (tmp_path / "trace").read_text().splitlines()
    assert trace[0].startswith("nginx -t -q -c") and trace[1].endswith("-g daemon off;")


def test_proxy_picks_the_custom_provider_and_keeps_a_port(tmp_path):
    r, conf = _proxy(tmp_path, MODEL="custom/m", CUSTOM_URL="http://10.0.0.7:8000/v1",
                     CUSTOM_KEY="k", ONYXIA_URL="https://llm.example.org/api", ONYXIA_KEY="o")
    assert r.returncode == 0, r.stderr
    assert "proxy_pass http://10.0.0.7:8000/v1/models;" in conf
    assert "proxy_set_header Host 10.0.0.7:8000;" in conf and '"Bearer k"' in conf


def test_proxy_without_gateway_answers_503(tmp_path):
    """Agent claude, ou Secret sans URL/cle opencode : le mandataire demarre (l'etape suivante
    ne bloque pas) mais ne relaie rien ; le pre-controle d'opencode voit le 503."""
    r, conf = _proxy(tmp_path, MODEL="claude-opus-5-5")
    assert r.returncode == 0, r.stderr
    api = conf[:conf.index("stream {")]
    assert "proxy_pass" not in api and api.count("return 503") == 2


@pytest.mark.parametrize("env", [
    {"ONYXIA_URL": "ftp://llm.example.org/api", "ONYXIA_KEY": "k"},
    {"ONYXIA_URL": "https://llm.example.org;evil/api", "ONYXIA_KEY": "k"},
    {"ONYXIA_URL": "https://llm.example.org/a pi", "ONYXIA_KEY": "k"},
    {"ONYXIA_URL": "https://llm.example.org/api", "ONYXIA_KEY": 'k";\n return 200 "x'},
    {"ONYXIA_URL": "https://llm.example.org/api", "ONYXIA_KEY": "k$host"},
])
def test_proxy_refuses_values_that_would_break_its_config(tmp_path, env):
    r, _ = _proxy(tmp_path, **env)
    assert r.returncode == 1 and "mandataire :" in r.stderr
    assert not (tmp_path / "trace").exists()                    # nginx jamais lance


def _relay_map(conf: str) -> dict[str, str]:
    m = re.search(r"map \$ssl_preread_server_name \$relay_upstream \{(.*?)\}", conf,
                  re.DOTALL)
    assert m, conf
    return dict(line.strip().rstrip(";").split() for line in m.group(1).strip().splitlines())


@pytest.mark.parametrize("env", [
    {"ONYXIA_URL": "https://llm.example.org/api", "ONYXIA_KEY": "k"},
    {"MODEL": "claude-opus-5-5"},               # sans passerelle : le relais tourne quand meme
])
def test_proxy_relays_exactly_the_package_indexes_by_sni(tmp_path, env):
    """Relais TLS par SNI vers les noms de PROXY_RELAY_HOSTS, sur leur port 443, et rien
    d'autre : un nom inconnu part vers un port ferme (connexion coupee, journalisee)."""
    r, conf = _proxy(tmp_path, **env)
    assert r.returncode == 0, r.stderr
    relay = _relay_map(conf)
    assert relay.pop("default") == "127.0.0.1:1"
    assert relay == {h: f"{h}:{RELAY_PORT}" for h in PROXY_RELAY_HOSTS}
    assert "hostnames" not in conf                              # noms exacts, sans joker
    stream = conf[conf.index("stream {"):]
    assert f"listen {RELAY_PORT};" in stream and "ssl_preread on;" in stream
    assert "proxy_pass $relay_upstream;" in stream
    assert "resolver 169.254.25.10 ipv6=off" in stream           # DNS du pod
    assert "ssl_certificate" not in conf                        # aucun dechiffrement
    assert '"$ssl_preread_server_name" $status' in stream       # nom demande journalise


@pytest.mark.parametrize("resolv", ["", "nameserver fe80::1\n", "nameserver 1.2.3.4; evil\n"])
def test_proxy_needs_the_pod_dns_for_its_relay(tmp_path, resolv):
    r, _ = _proxy(tmp_path, resolv=resolv, MODEL="claude-opus-5-5")
    assert r.returncode == 1 and "DNS du pod" in r.stderr
    assert not (tmp_path / "trace").exists()


def test_bench_script_refuses_to_run_without_the_proxy(run_script):
    r, trace, _ = run_script(BENCH_MODEL_PROXY_URL="http://:8080/v1")
    assert r.returncode == 1 and "mandataire du modele" in r.stderr and trace == ""
    assert PROXY_DUMMY_KEY not in TEMPLATE_TEXT                 # la cle bidon vient du banc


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
    "BENCH_MODEL_PROXY_URL": "http://10.233.1.5:8080/v1",
    "BENCH_MODEL_PROXY_SELECTOR": "bench/role=model-proxy,workflows.argoproj.io/workflow=wf-1",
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
