"""Sandbox Harbor sur un Kubernetes « nu » (Onyxia) : un Job par sandbox, pilote par `kubectl`.

Harbor 0.28 n'a pas de sandbox Kubernetes generique (gke exige gcloud + Artifact Registry, ack
exige OpenKruise, openshift exige `oc`). Celui-ci reprend la mecanique eprouvee de l'ancien
harnais (tag legacy-harness-v0) : Job dont le conteneur ne fait que `sleep`, commandes par
`kubectl exec`, transferts par tar. Tout passe par les binaires `kubectl`/`tar` (pas de
dependance `kubernetes`).

Deux roles (bench/core/common.py) :

* agent : le workspace initial (fixtures commitees + fichiers non suivis, bench/workspace.py) est
  pousse dans `workdir`. Les cles de l'agent ne passent PAS par le pod : Harbor les resout sur
  l'hote (`agents[].env` du job) et les ajoute a l'env de chaque exec de l'agent (`_merge_env`),
  qui part dans le script sur stdin - ni Secret Kubernetes, ni manifeste, ni argv ;
* verifier : ni cle ni workspace initial - Harbor y restaure les artefacts collectes ; le
  sandbox y depose le code de notation dans /opt/bench-lib (bench/core/benchlib.py).

Points d'attention (cf. docs/harbor-rewrite-plan.md) :

* Harbor lance certaines operations avec `user="root"` (rm des fichiers de recompense, chmod,
  tar des artefacts). Les pods Onyxia tournent en uid 1000 sans sudo : on execute tout sous
  l'utilisateur de l'image, et /logs, /tests, /solution, /opt/bench-lib sont des emptyDir
  (inscriptibles par tous) pour que ces operations reussissent quand meme.
* Aucun secret en ligne de commande : l'env de `exec()` et la commande passent par stdin.
* Reseau : la politique de Harbor (`network_mode` de la tache, `extra_allowed_hosts` du job, cf.
  harbor/trial/network_policy.py) devient une NetworkPolicy par essai, creee AVANT le Job (aucun
  pod ne tourne ouvert) et rattachee a lui : `no-network` = aucune sortie ; `allowlist` = le DNS
  du cluster et les IPv4 des hotes autorises, resolues ici au demarrage. Filtrage PAR IP : un
  hote derriere une IP partagee (l'ingress de la plateforme, qui porte aussi la passerelle LLM)
  ouvre tout ce que sert cette IP. D'ou le mandataire du modele (`model_proxy_*`) : l'agent ne
  joint que ses pods (selecteur de labels, un port), qui ne relaient que l'API du modele et
  detiennent seuls la cle (cf. README). Les index de paquets declares par une tache
  (PROXY_RELAY_HOSTS) passent par le meme mandataire : relais TLS par SNI sur RELAY_PORT, leurs
  noms resolus vers lui (hostAliases). Chaque pod restreint verifie que sa politique
  s'applique (API Kubernetes injoignable), sinon l'essai s'arrete.
* Annulation (timeout agent) : le processus distant est tue par groupe de processus.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import (
    EnvironmentCapabilities,
    EnvironmentResourceCapabilities,
)
from harbor.environments.options import EnvironmentOptions
from harbor.models.task.config import (
    NetworkAllowlistEntryType,
    NetworkMode,
    classify_network_allowlist_entry,
)
from harbor.models.trial.config import ResourceMode
from harbor.trial.errors import EnvironmentStartTimeoutError
from pydantic import Field

from bench.core.benchlib import write_lib
from bench.core.common import (
    GIT_IDENTITY_ENV,
    LIB_DIR,
    LOG_SUBDIRS,
    LOGS_DIR,
    ROLE_AGENT,
    bench_env,
    detect_role,
)
from bench.workspace import build_initial_workspace

# Image Onyxia de BASE des essais. Choix, verifie sur la chaine d'images
# InseeFrLab/images-datascience :
#   * `r-python-julia` : R + Python (+ uv, quarto, duckdb, git, curl, tar, kubectl...) ; t05/t26
#     demandent du R, une image Python seule handicaperait l'agent sur ces taches ;
#   * variante `vscode` : c'est elle qui embarque `opencode` (install-opencode.sh) ; aucune image
#     Onyxia n'embarque node/npm ;
#   * tag DATE, pas le flottant `r4.6.1-py3.13.15` : fige R, Python et la version d'opencode
#     cuite dans l'image, donc des runs comparables dans le temps.
# amd64 uniquement, ~2,8 Gio. C'est le `ARG BASE_IMAGE` de docker/pod/Dockerfile.
UPSTREAM_POD_IMAGE = "inseefrlab/onyxia-vscode-r-python-julia:r4.6.1-py3.13.15-2026.09.07"

# Version de Claude Code cuite dans l'image des essais (`ARG CLAUDE_VERSION` du Dockerfile) :
# epinglee, sinon la version deriverait d'un run a l'autre.
DEFAULT_POD_CLAUDE_VERSION = "2.1.286"
# opencode 2.x a la place de celui de la base (1.18.29, que bench.agents.BenchOpenCode refuse) :
# `ARG OPENCODE_VERSION` du Dockerfile, meme raison d'epingler.
DEFAULT_POD_OPENCODE_VERSION = "2.6.1"

# Image par defaut des essais (`[environment].docker_image` de chaque task.toml) : la base
# ci-dessus + Claude Code + les bibliotheques des taches, construite et publiee par
# .github/workflows/pod-image.yml. Tag = <tag de la base>-claude<version>-opencode<version> :
# epingle, donc comparable dans le temps. Le paquet GHCR doit etre PUBLIC (les Jobs n'ont pas
# d'imagePullSecrets). tests/test_pod_image_files.py echoue si ce tag diverge du Dockerfile ou
# du workflow.
DEFAULT_POD_IMAGE = ("ghcr.io/micedre/onyxia-agent-bench-pod:r4.6.1-py3.13.15-2026.09.07"
                     f"-claude{DEFAULT_POD_CLAUDE_VERSION}-opencode{DEFAULT_POD_OPENCODE_VERSION}")

LABEL_APP = "app"
APP_VALUE = "onyxia-agent-bench"
LABEL_RUN_ID = "bench/run-id"
LABEL_ROLE = "bench/role"
LABEL_SESSION = "bench/session"
# Campagne : tous les jobs Harbor d'un meme `bench job` (une tache a modele impose part dans un
# job a part, avec son propre bench/run-id). Sert au menage de fin de workflow Argo (argo/harbor-workflowtemplate.yaml).
LABEL_CAMPAIGN = "bench/campaign"
# Label que le controleur Job pose sur ses pods : selecteur de la NetworkPolicy de l'essai.
LABEL_JOB_NAME = "job-name"

RESOLV_CONF = Path("/etc/resolv.conf")
# DNS des pods d'essai (dnsPolicy ClusterFirst) : les serveurs de /etc/resolv.conf de
# l'orchestrateur, pod du meme cluster - sur Onyxia, NodeLocal DNS (169.254.25.10), qu'aucun
# selecteur de pods ne designe ; plus CoreDNS/kube-dns, cas general.
KUBE_DNS_PEER = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                 "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}
DNS_PORTS = [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]
# Index de paquets relayes par le mandataire du modele (argo/harbor-workflowtemplate.yaml, bloc
# `stream`) : relais TLS par SNI, sans dechiffrement, vers ces seuls noms. Une tache les declare
# (`[environment] allowed_hosts`) ; son pod d'agent les resout vers le mandataire (hostAliases)
# et ne joint que lui, sur RELAY_PORT. Filtrer ces CDN par IP serait fragile et ouvrirait tout ce
# qu'ils servent. PPM sert ses binaires R par une redirection 307 vers rspm-sync.rstudio.com.
# Le `map` du gabarit doit lister exactement ces noms (tests/test_argo_workflow.py).
PROXY_RELAY_HOSTS = ("pypi.org", "files.pythonhosted.org",
                     "packagemanager.posit.co", "rspm-sync.rstudio.com")
RELAY_PORT = 443
# Controle de la politique dans un pod restreint : l'API Kubernetes (toujours dans l'env d'un
# conteneur, hors de toute liste blanche) doit etre injoignable.
NETWORK_PROBE = ('h="${KUBERNETES_SERVICE_HOST:-1.1.1.1}"; p="${KUBERNETES_SERVICE_PORT:-443}"; '
                 'if timeout 2 bash -c "exec 3<>/dev/tcp/$h/$p" 2>/dev/null; '
                 'then echo "OUVERT $h:$p"; else echo "FERME $h:$p"; fi')
# La politique d'un pod tout juste demarre peut n'etre programmee par le CNI (Calico) qu'un
# instant apres : constate le 2026-12-18, un pod dont l'image etait deja sur le noeud avait
# l'API ouverte a sa premiere sonde. On resonde jusqu'a ce delai avant de conclure.
NETWORK_ENFORCE_DEADLINE_S = 30.0
NETWORK_RETRY_S = 1.0


class BenchNetworkNotEnforcedError(RuntimeError):
    """La NetworkPolicy d'un essai n'est pas appliquee (CNI qui l'ignore ?) : l'agent aurait eu
    le reseau ouvert. Ni nouvel essai ni note (agents.BENCH_ERROR_POLICY), statut `error`."""

# Dossiers que Harbor (ou nos scripts) ecrit hors du workspace : emptyDir monte a cet endroit.
EMPTYDIR_MOUNTS = (LOGS_DIR, "/tests", "/solution", LIB_DIR)

_SA_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


class OnyxiaK8sOptions(EnvironmentOptions):
    """Options (`--ek cle=valeur` ou `environment.kwargs` du job)."""

    namespace: str | None = Field(
        default=None, description="Namespace k8s (defaut : celui du compte de service).")
    campaign: str | None = Field(
        default=None, description="Valeur du label bench/campaign (defaut : nom du job).")
    # Tirage a froid de l'image sur un noeud neuf : ~2 min 25 s (phase 0), > 3 min (phase 4),
    # > 18 min sur deux noeuds (phase 6 : 6 essais perdus sur 50). Doit rester sous le delai de
    # demarrage de Harbor (build_timeout_sec x environment_build_timeout_multiplier : 1800 s
    # dans les jobs generes, cf. jobgen), qui masquerait sinon notre diagnostic.
    ready_timeout_sec: int = Field(default=1500, description="Attente max du pod Ready.")
    max_lifetime_sec: int = Field(
        default=4 * 3600, description="Duree de vie max du pod (sleep + activeDeadlineSeconds).")
    # Image des pods d'essai (agent et verifier). Defaut : [environment].docker_image de la
    # tache. Sert a comparer deux images (versions d'agent) sans toucher aux task.toml.
    image: str | None = Field(
        default=None, description="Image des pods d'essai (defaut : celle du task.toml).")
    # Memoire : 1Gi/4Gi comme l'ancien harnais jusqu'a la phase 6, ou ~9 % des pods agents ont
    # ete tues (OOMKilled). Cause : opencode 1.18.29 grossit de 20 a 60 MiB/s tant que le
    # modele n'a pas fini de repondre (docs/harbor-rebaseline-report.md, « Fiabilite ») ; un
    # plafond de 16Gi n'y changeait rien (11 agents tues sur 50). 2Gi demandes (pic median
    # observe ~1,8 Gi : placement sur un noeud qui les a), 8Gi de plafond. Le plafond ne
    # reserve rien sur le noeud tant que requests < limits ; le pod verifier, qui a les memes
    # ressources, ne demarre qu'apres la suppression du pod agent.
    #
    # Ressources a la Harbor (cf. `_resources`) : `cpus`/`memory_mb` de la tache, ou
    # `override_cpus`/`override_memory_mb` du job, donnent le PLAFOND ; sans valeur, ceux-ci.
    # La requete est un PLANCHER (pod Burstable), ramene au plafond s'il le depasse.
    cpu_request: str = Field(default="500m", description="CPU demande (plancher).")
    mem_request: str = Field(default="2Gi", description="Memoire demandee (plancher).")
    cpu_limit: str = Field(default="2", description="Plafond CPU sans valeur de tache/job.")
    mem_limit: str = Field(default="8Gi", description="Plafond memoire sans valeur de tache/job.")
    # Mandataire du modele (pod du namespace, demarre par le workflow Argo : argo/README.md).
    # L'hote du mandataire dans la liste blanche devient une regle a selecteur de pods, sur son
    # seul port : son IP de pod peut changer, et une NetworkPolicy ne doit pas raisonner en IP
    # de pod. Renseignes par `bench job` (jobgen) quand le mandataire est fourni.
    model_proxy_host: str | None = Field(
        default=None, description="Hote du mandataire du modele (tel qu'en liste blanche).")
    model_proxy_selector: dict[str, str] | None = Field(
        default=None, description="Labels des pods du mandataire (podSelector).")
    model_proxy_port: int = Field(default=8080, description="Port du mandataire.")


_MEM_UNITS = {"": 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12,
              "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


def cpu_millis(quantity: str) -> int:
    """Quantite CPU Kubernetes ("500m", "2", "1.5") -> millicoeurs."""
    q = str(quantity)
    return int(q[:-1]) if q.endswith("m") else round(float(q) * 1000)


def mem_bytes(quantity: str) -> int:
    """Quantite memoire Kubernetes ("2Gi", "4096Mi", "1G") -> octets."""
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(Ki|Mi|Gi|Ti|k|M|G|T)?", str(quantity))
    if not m:
        raise ValueError(f"quantite memoire invalide : {quantity!r}")
    return int(float(m.group(1)) * _MEM_UNITS[m.group(2) or ""])


def cpu_quantity(cpus: float) -> str:
    """`cpus` de Harbor (coeurs, fractionnaires admis) -> quantite Kubernetes."""
    millis = round(float(cpus) * 1000)
    return str(millis // 1000) if millis % 1000 == 0 else f"{millis}m"


def sanitize_label(s: str) -> str:
    """Rend `s` valide comme valeur de label Kubernetes (DNS-1123, <=63 car.)."""
    s = re.sub(r"[^A-Za-z0-9_.-]", "-", str(s)).strip("-_.")
    return (s or "x")[:63]


def _kubectl(args: list[str], *, input_bytes: bytes | None = None,
             timeout: float | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(["kubectl", *args], input=input_bytes, capture_output=True,
                       timeout=timeout, check=False)
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"`kubectl {' '.join(args)}` a echoue (code {r.returncode}) : {err}")
    return r


def kubectl_apply(manifest: dict, *, timeout: float = 30) -> dict:
    """Cree/actualise un objet via `kubectl apply -f -`, manifeste passe par stdin (jamais en
    argument de commande). Renvoie l'objet tel que cree ({} si kubectl ne l'affiche pas)."""
    r = _kubectl(["apply", "-f", "-", "-o", "json"],
                 input_bytes=json.dumps(manifest).encode("utf-8"), timeout=timeout)
    try:
        return json.loads(r.stdout or b"{}")
    except ValueError:
        return {}


def dns_servers(path: Path | None = None) -> list[str]:
    """Serveurs DNS IPv4 de /etc/resolv.conf (ceux des pods d'essai : meme cluster)."""
    try:
        lines = (path or RESOLV_CONF).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                if ipaddress.ip_address(parts[1]).version == 4:
                    out.append(parts[1])
            except ValueError:
                continue
    return out


def resolve_ipv4(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def allowlist_cidrs(hosts: list[str], resolve=None) -> dict[str, list[str]]:
    """{entree : [CIDR IPv4]} : un nom -> ses adresses resolues ICI (une IP qui change en cours
    d'essai n'est pas suivie), une adresse -> /32, une plage telle quelle. Un nom sans adresse
    est une erreur : l'agent n'aurait pas sa destination."""
    resolve = resolve or resolve_ipv4
    out: dict[str, list[str]] = {}
    for host in hosts:
        kind = classify_network_allowlist_entry(host)
        if kind == NetworkAllowlistEntryType.IPV4_ADDRESS:
            out[host] = [f"{host}/32"]
        elif kind == NetworkAllowlistEntryType.IPV4_CIDR:
            out[host] = [host]
        elif kind == NetworkAllowlistEntryType.HOSTNAME:
            try:
                ips = resolve(host)
            except OSError as e:
                raise RuntimeError(f"{host} : resolution DNS impossible ({e})") from e
            if not ips:
                raise RuntimeError(f"{host} : aucune adresse IPv4")
            out[host] = [f"{ip}/32" for ip in ips]
        else:   # Harbor les refuse avant (capabilities) ; garde-fou
            raise ValueError(f"entree de liste blanche non prise en charge : {host} ({kind.value})")
    return out


def network_policy_manifest(name: str, namespace: str, labels: dict[str, str],
                            mode: NetworkMode, cidrs: list[str],
                            dns: list[str], *, pods: dict[str, str] | None = None,
                            pods_ports: list[int] | tuple[int, ...] = ()) -> dict | None:
    """NetworkPolicy des pods du Job `name` (None si `public`) : aucune entree ; en sortie,
    rien (`no-network`) ou le DNS et les CIDR autorises (`allowlist`), plus les pods de labels
    `pods` (le mandataire du modele) sur leurs seuls ports `pods_ports`."""
    if mode == NetworkMode.PUBLIC:
        return None
    egress: list[dict[str, Any]] = []
    if mode == NetworkMode.ALLOWLIST:
        egress.append({"to": [*({"ipBlock": {"cidr": f"{ip}/32"}} for ip in dns), KUBE_DNS_PEER],
                       "ports": DNS_PORTS})
        if cidrs:
            egress.append({"to": [{"ipBlock": {"cidr": c}} for c in sorted(set(cidrs))]})
        if pods:
            if not pods_ports:
                raise ValueError("pods autorises sans port")
            egress.append({"to": [{"podSelector": {"matchLabels": dict(pods)}}],
                           "ports": [{"protocol": "TCP", "port": port}
                                     for port in sorted(set(pods_ports))]})
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": namespace, "labels": labels},
            "spec": {"podSelector": {"matchLabels": {LABEL_JOB_NAME: name}},
                     "policyTypes": ["Ingress", "Egress"], "egress": egress}}


def kubectl_delete(kind: str, name: str, namespace: str, *, timeout: float = 30) -> None:
    try:
        subprocess.run(["kubectl", "delete", kind, name, "-n", namespace,
                        "--ignore-not-found=true", "--wait=false"],
                       capture_output=True, timeout=timeout + 15, check=False)
    except subprocess.TimeoutExpired:
        pass  # le TTL/activeDeadline cote cluster prend le relais


def _pod_names(job_name: str, namespace: str) -> list[str]:
    r = subprocess.run(["kubectl", "get", "pod", "-l", f"job-name={job_name}", "-n", namespace,
                        "-o", "jsonpath={.items[*].metadata.name}"],
                       capture_output=True, text=True, timeout=15, check=False)
    return r.stdout.split() if r.returncode == 0 else []


def wait_pod_exists(job_name: str, namespace: str, timeout_s: float) -> str:
    """Attend que le controleur Job ait cree le pod. `kubectl apply` rend la main des que le
    Job est persiste, avant la creation du pod ; `kubectl wait` sur un selecteur sans objet
    echoue immediatement ("no matching resources found") - constate sur de vrais runs."""
    deadline = time.time() + timeout_s
    while True:
        names = _pod_names(job_name, namespace)
        if names:
            return names[0]
        if time.time() >= deadline:
            raise RuntimeError(f"aucun pod cree pour le job {job_name} apres {timeout_s:.0f}s "
                               "(quota ResourceQuota ? controleur Job en retard ?)")
        time.sleep(2)


def wait_pod_ready(job_name: str, namespace: str, timeout_s: int) -> str:
    """Attend que le pod du Job existe puis soit Ready, renvoie son nom."""
    t0 = time.time()
    pod_name = wait_pod_exists(job_name, namespace, min(60, timeout_s))
    remaining = max(5, int(timeout_s - (time.time() - t0)))
    _kubectl(["wait", "--for=condition=Ready", "pod", pod_name, "-n", namespace,
              f"--timeout={remaining}s"], timeout=remaining + 15)
    return pod_name


def diagnose_job(job_name: str, namespace: str, *, timeout: float = 20) -> str:
    """Ce qu'il faut pour comprendre un pod jamais pret (quota, image, noeud...) : a appeler
    AVANT la suppression du Job, qui detruit ces informations."""
    chunks = []
    cmds = [
        ["kubectl", "get", "job", job_name, "-n", namespace, "-o", "yaml"],
        ["kubectl", "get", "pod", "-l", f"job-name={job_name}", "-n", namespace, "-o", "wide"],
    ]
    for pod in _pod_names(job_name, namespace)[:1]:
        cmds.append(["kubectl", "describe", "pod", pod, "-n", namespace])
    cmds.append(["kubectl", "get", "events", "-n", namespace, "--sort-by=.lastTimestamp",
                 "--field-selector", f"involvedObject.name={job_name}"])
    cmds.append(["kubectl", "get", "resourcequota", "-n", namespace, "-o", "wide"])
    for cmd in cmds:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                               check=False)
            chunks.append(f"$ {' '.join(cmd)}\n{r.stdout}{r.stderr}")
        except (subprocess.TimeoutExpired, OSError) as e:
            chunks.append(f"$ {' '.join(cmd)}\n[erreur: {e}]")
    return "\n\n".join(chunks)


def detect_namespace(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    try:
        return _SA_NAMESPACE_FILE.read_text().strip() or None
    except OSError:
        return None


def k8s_job_name(session_id: str) -> str:
    """Nom DNS-1123 (<= 52 car., le controleur Job suffixe le nom du pod) et stable pour une
    session donnee ; le hash evite les collisions apres troncature."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()[:8]
    base = re.sub(r"[^a-z0-9-]+", "-", session_id.lower()).strip("-")
    return f"hb-{base[:39].rstrip('-')}-{digest}"


def build_exec_script(command: str, *, env: dict[str, str] | None, cwd: str | None) -> str:
    """Script shell envoye par stdin a `kubectl exec` (jamais en argument)."""
    lines = ["set -a"]
    for key, value in (env or {}).items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"nom de variable d'environnement invalide : {key!r}")
        lines.append(f"{key}={shlex.quote(value)}")
    lines.append("set +a")
    if cwd:
        lines.append(f"cd {shlex.quote(cwd)} || exit 1")
    lines.append(command)
    return "\n".join(lines) + "\n"


# Wrapper distant (texte fixe ; $1 = jeton aleatoire de l'exec, sans donnee) : recopie le script
# recu sur stdin dans un fichier prive, l'execute dans son propre groupe de processus (pour pouvoir
# le tuer en bloc), stdin ferme.
_REMOTE_WRAPPER = (
    'umask 077; f="/tmp/.bench-exec-$1"; cat > "$f"; '
    'setsid sh "$f" </dev/null & pid=$!; echo "$pid" > "$f.pid"; '
    'wait "$pid"; rc=$?; rm -f "$f" "$f.pid"; exit "$rc"'
)
# /bin/sh de l'image = dash : son `kill` refuse `--`, d'ou `kill -TERM -<pgid>` (constate en
# phase 0). Reessaie si le fichier pid n'est pas encore ecrit (annulation tres precoce).
_REMOTE_KILL = (
    'p="/tmp/.bench-exec-$1.pid"; i=0; '
    'while [ ! -s "$p" ] && [ -e "/tmp/.bench-exec-$1" ] && [ $i -lt 5 ]; do sleep 1; i=$((i+1)); done; '
    '[ -s "$p" ] || exit 0; g=$(cat "$p"); '
    'kill -TERM "-$g" 2>/dev/null; sleep 2; kill -KILL "-$g" 2>/dev/null; exit 0'
)


class OnyxiaK8sEnvironment(BaseEnvironment):
    options_model = OnyxiaK8sOptions
    # Controle de la NetworkPolicy, une fois par processus (cf. _check_network_enforced) ; un
    # echec arrete tous les essais suivants du processus.
    _network_verified: ClassVar[bool] = False
    _network_broken: ClassVar[str | None] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        opts: OnyxiaK8sOptions = self.options  # type: ignore[assignment]
        self._opts = opts
        self._namespace = detect_namespace(opts.namespace)
        if not self._namespace:
            raise ValueError("namespace k8s introuvable : passer --ek namespace=<ns>")
        self._job_name = k8s_job_name(self.session_id)
        self._pod_name: str | None = None
        self._has_network_policy = False
        self.role = detect_role(self.session_id)

    # ------------------------------------------------------------------ Harbor metadata
    @staticmethod
    def type() -> str:
        return "onyxia-k8s"

    @property
    def capabilities(self) -> EnvironmentCapabilities:
        # Politique fixee au demarrage (NetworkPolicy du pod) : pas de changement en cours
        # d'essai ; noms resolus en IPv4 ici, pas de joker ni d'IPv6.
        return EnvironmentCapabilities(
            disable_internet=True, network_allowlist=True, network_allowlist_hostnames=True,
            network_allowlist_ipv4_addresses=True, network_allowlist_ipv4_cidrs=True)

    @classmethod
    def resource_capabilities(cls) -> EnvironmentResourceCapabilities:
        return EnvironmentResourceCapabilities(cpu_limit=True, cpu_request=True,
                                               memory_limit=True, memory_request=True,
                                               fractional_cpus=True)

    def _resources(self) -> dict[str, dict[str, str]]:
        """Requetes et plafonds du conteneur, d'apres la politique de ressources de Harbor.

        Mode `auto` (defaut) = `limit` : la valeur de la tache (`cpus`, `memory_mb`) ou du job
        (`override_*`) est le PLAFOND, et la requete reste le plancher du sandbox (ramene au
        plafond s'il le depasse) - pod Burstable. `request` : la valeur est la requete (le
        plafond par defaut monte jusqu'a elle si besoin). `guarantee` : requete = plafond =
        valeur (pod Guaranteed si CPU et memoire le sont). Sans valeur ou en mode `ignore` :
        plancher et plafond par defaut du sandbox."""
        opts = self._opts
        out: dict[str, dict[str, str]] = {"requests": {}, "limits": {}}
        for res, floor, default_limit, to_quantity, size in (
                ("cpu", opts.cpu_request, opts.cpu_limit, cpu_quantity, cpu_millis),
                ("memory", opts.mem_request, opts.mem_limit, lambda mb: f"{mb}Mi", mem_bytes)):
            limit_value = self._resource_limit_value(res, auto_mode=ResourceMode.LIMIT)
            request_value = self._resource_request_value(res, auto_mode=ResourceMode.LIMIT)
            limit = to_quantity(limit_value) if limit_value is not None else default_limit
            request = to_quantity(request_value) if request_value is not None else floor
            if size(request) > size(limit):
                if request_value is None:
                    request = limit         # plancher au-dessus d'un petit plafond de tache
                else:
                    limit = request         # requete explicite au-dessus du plafond par defaut
            out["requests"][res] = request
            out["limits"][res] = limit
        return out

    def _validate_definition(self):
        if not self.task_env_config.docker_image:
            raise ValueError("onyxia-k8s exige [environment].docker_image (pas de build d'image)")

    @property
    def image(self) -> str:
        """Image des pods de cet essai : l'option `image` si donnee, sinon celle de la tache."""
        return self._opts.image or self.task_env_config.docker_image or ""

    @property
    def run_label(self) -> str:
        """Label bench/run-id : le dossier du job Harbor (`<jobs>/<job>/<essai>`), unique par job
        et repris tel quel par `harbor job resume`."""
        return sanitize_label(self.trial_paths.trial_dir.parent.name)

    @classmethod
    def preflight(cls, kwargs: dict[str, Any] | None = None) -> None:
        """Avant la mise en file des trials : kubectl, namespace, droits. (Les cles de l'agent
        sont resolues par Harbor au lancement du job : une variable absente l'arrete avant tout
        pod.) Un Job reste d'une execution interrompue est remplace au demarrage de la meme
        session (`start` supprime d'abord le sien) ; les autres expirent
        (`activeDeadlineSeconds`), ou partent avec le menage de la campagne (Argo)."""
        super().preflight(kwargs)
        if not shutil.which("kubectl"):
            raise SystemExit("kubectl introuvable dans le PATH")
        opts: OnyxiaK8sOptions = cls.parse_options(kwargs)  # type: ignore[assignment]
        ns = detect_namespace(opts.namespace)
        if not ns:
            raise SystemExit("namespace k8s introuvable : passer --ek namespace=<ns>")
        # `kubectl auth can-i create pods/exec` lit « le pod NOMME exec » : une sous-ressource
        # se demande par --subresource (constate en phase 6 avec le compte de service d'Argo,
        # qui n'a pas le droit de creer des pods ; le test sous un compte d'admin passait).
        rights = [("create", "jobs", None), ("delete", "jobs", None), ("create", "pods", "exec"),
                  *((verb, "networkpolicies", None) for verb in ("get", "create", "patch",
                                                                  "delete"))]
        for verb, res, sub in rights:
            argv = ["kubectl", "auth", "can-i", verb, res, "-n", ns]
            if sub:
                argv.append(f"--subresource={sub}")
            r = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
            if r.stdout.strip() != "yes":
                raise SystemExit(f"droits k8s insuffisants : `{' '.join(argv[1:])}` "
                                 f"-> {r.stdout.strip() or r.stderr.strip()}")

    # ------------------------------------------------------------------ cycle de vie
    def _labels(self) -> dict[str, str]:
        opts = self._opts
        return {
            LABEL_APP: APP_VALUE,
            LABEL_RUN_ID: self.run_label,
            LABEL_ROLE: self.role,
            LABEL_SESSION: sanitize_label(self.session_id),
            LABEL_CAMPAIGN: sanitize_label(opts.campaign) if opts.campaign else self.run_label,
            "bench/task": sanitize_label(self.environment_name),
        }

    def _k8s_network_policy(self) -> dict | None:
        """NetworkPolicy de cet essai d'apres la politique de Harbor (None : reseau ouvert).
        Resout les noms autorises (bloquant : a appeler hors de la boucle)."""
        policy = self.network_policy
        opts = self._opts
        cidrs: list[str] = []
        ports: list[int] = []
        if policy.network_mode == NetworkMode.ALLOWLIST:
            hosts = list(policy.allowed_hosts)
            proxy = opts.model_proxy_host
            if proxy and proxy in hosts:
                if not opts.model_proxy_selector:
                    raise ValueError(f"mandataire {proxy} sans model_proxy_selector : la "
                                     "politique ne saurait pas designer ses pods")
                hosts.remove(proxy)
                ports.append(opts.model_proxy_port)
                self.logger.info(f"reseau {self.role} : {proxy} -> pods "
                                 f"{opts.model_proxy_selector} port {opts.model_proxy_port}")
            relayed = self._relay_hosts()       # leve si le mandataire manque
            if relayed:
                hosts = [h for h in hosts if h not in relayed]
                ports.append(RELAY_PORT)
                self.logger.info(f"reseau {self.role} : {', '.join(relayed)} -> relais du "
                                 f"mandataire {proxy} port {RELAY_PORT}")
            for host, blocks in allowlist_cidrs(hosts).items():
                self.logger.info(f"reseau {self.role} : {host} -> {', '.join(blocks)}")
                cidrs += blocks
        return network_policy_manifest(self._job_name, self._namespace, self._labels(),
                                       policy.network_mode, cidrs, dns_servers(),
                                       pods=opts.model_proxy_selector if ports else None,
                                       pods_ports=ports)

    def _relay_hosts(self) -> list[str]:
        """Noms de la liste blanche que relaie le mandataire (PROXY_RELAY_HOSTS). Ils exigent
        le mandataire et son IP (hostAliases) : sans lui, erreur plutot qu'un filtrage par IP
        des CDN des index de paquets."""
        policy = self.network_policy
        if policy.network_mode != NetworkMode.ALLOWLIST:
            return []
        relayed = sorted(h for h in policy.allowed_hosts if h in PROXY_RELAY_HOSTS)
        if not relayed:
            return []
        opts = self._opts
        if not (opts.model_proxy_host and opts.model_proxy_selector):
            raise ValueError(f"{', '.join(relayed)} : relayes par le mandataire du modele, "
                             "absent (model_proxy_host / model_proxy_selector)")
        try:
            ipaddress.IPv4Address(opts.model_proxy_host)
        except ValueError:
            raise ValueError(f"{', '.join(relayed)} : le relais exige l'IPv4 du mandataire "
                             f"(hostAliases), pas {opts.model_proxy_host!r}") from None
        return relayed

    def _manifest(self) -> dict:
        opts = self._opts
        labels = self._labels()
        relayed = self._relay_hosts()
        container: dict[str, Any] = {
            "name": "cell",
            "image": self.image,
            "command": ["sleep", str(opts.max_lifetime_sec)],
            "env": [{"name": k, "value": v} for k, v in GIT_IDENTITY_ENV.items()],
            "resources": self._resources(),
            "volumeMounts": [{"name": self._volume_name(p), "mountPath": p}
                             for p in EMPTYDIR_MOUNTS],
        }
        return {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": self._job_name, "namespace": self._namespace,
                         "labels": labels},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": opts.max_lifetime_sec,
                "ttlSecondsAfterFinished": 120,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "restartPolicy": "Never",
                        # Ni jeton d'API Kubernetes ni variables des Services du namespace : un
                        # agent (shell) n'a rien a y faire - en phase 6, un agent a trouve et
                        # interroge le serveur MLflow du namespace via MLFLOW_*_PORT.
                        "automountServiceAccountToken": False,
                        "enableServiceLinks": False,
                        # PID 1 = `sleep`, qui ignore SIGTERM : sans cela le pod reste 30 s en
                        # Terminating et chevauche le pod suivant (constate en phase 0).
                        "terminationGracePeriodSeconds": 1,
                        # Index de paquets declares par la tache : leurs noms menent au
                        # mandataire, qui relaie le flux TLS tel quel (certificat d'origine).
                        **({"hostAliases": [{"ip": opts.model_proxy_host,
                                             "hostnames": relayed}]} if relayed else {}),
                        "containers": [container],
                        "volumes": [{"name": self._volume_name(p), "emptyDir": {}}
                                    for p in EMPTYDIR_MOUNTS],
                    },
                },
            },
        }

    @staticmethod
    def _volume_name(path: str) -> str:
        return "bench" + re.sub(r"[^a-z0-9]+", "-", path.lower()).rstrip("-")

    def _failure_report_path(self) -> Path:
        return self.trial_paths.trial_dir / f"k8s_failure__{self.role}.txt"

    async def _delete_job(self, timeout_sec: int = 90) -> None:
        """Supprime le Job ET attend la disparition de ses pods (cascade foreground) : avec la
        cascade par defaut, `--wait` ne porte que sur l'objet Job et le pod lui survit."""
        argv = ["kubectl", "delete", "job", self._job_name, "-n", self._namespace,
                "--ignore-not-found=true", "--cascade=foreground", "--wait=true",
                f"--timeout={timeout_sec}s"]
        try:
            rc, _, err = await self._run(argv, timeout_sec=timeout_sec + 15)
            if rc != 0:
                self.logger.warning(f"suppression du Job {self._job_name} : "
                                    f"{err.decode(errors='replace').strip()}")
        except TimeoutError:
            self.logger.warning(f"suppression du Job {self._job_name} : delai depasse "
                                "(activeDeadlineSeconds/TTL prennent le relais)")

    async def start(self, force_build: bool) -> None:
        cls = type(self)
        if cls._network_broken:
            raise BenchNetworkNotEnforcedError(cls._network_broken)
        await self._delete_job(timeout_sec=60)
        # NetworkPolicy AVANT le Job : le pod est filtre des sa creation.
        try:
            policy = await asyncio.to_thread(self._k8s_network_policy)
            if policy is not None:
                await asyncio.to_thread(kubectl_apply, policy)
                self._has_network_policy = True
        except RuntimeError as e:
            raise EnvironmentStartTimeoutError(f"NetworkPolicy k8s non creee : {e}") from e
        try:
            job = await asyncio.to_thread(kubectl_apply, self._manifest())
        except RuntimeError as e:
            await self._delete_network_policy()
            raise EnvironmentStartTimeoutError(f"creation du Job k8s echouee : {e}") from e
        if policy is not None:
            await self._attach_network_policy(policy, job)
        try:
            self._pod_name = await asyncio.to_thread(
                wait_pod_ready, self._job_name, self._namespace,
                self._opts.ready_timeout_sec)
        except (RuntimeError, subprocess.TimeoutExpired) as e:
            # Diagnostic AVANT suppression (describe/events disparaissent avec le Job).
            try:
                diag = await asyncio.to_thread(diagnose_job, self._job_name, self._namespace)
                self._failure_report_path().write_text(
                    f"job={self._job_name} : pod jamais pret : {e}\n\n{diag}\n", encoding="utf-8")
            except Exception as de:  # noqa: BLE001 - diagnostic best-effort
                self.logger.warning(f"diagnostic k8s impossible : {de!r}")
            await self.stop(delete=True)
            raise EnvironmentStartTimeoutError(f"pod jamais pret : {e}") from e
        workdir = self.task_env_config.workdir
        if not workdir:
            raise ValueError("onyxia-k8s exige [environment].workdir (workspace de la cellule)")
        # Comme le WORKDIR d'une image Docker : le dossier existe des le depart, dans les deux
        # roles (exec() s'y place par defaut). Idem pour les dossiers de logs conventionnels de
        # Harbor (sinon l'artefact conventionnel /logs/artifacts est note « failed »).
        dirs = [workdir, *LOG_SUBDIRS]
        res = await self.exec("mkdir -p " + " ".join(shlex.quote(d) for d in dirs), cwd="/")
        if res.return_code != 0:
            raise RuntimeError(f"creation de {workdir} impossible : {res.stderr}")
        if self._has_network_policy:
            await self._check_network_enforced()
        if self.role == ROLE_AGENT:
            await self._seed_workspace(workdir)
        else:
            await self._upload_bench_lib()

    async def _seed_workspace(self, workdir: str) -> None:
        with tempfile.TemporaryDirectory(prefix="bench-seed-") as tmp:
            ws = await asyncio.to_thread(build_initial_workspace, self.environment_dir,
                                         Path(tmp) / "ws")
            await self.upload_dir(ws, workdir)

    async def _upload_bench_lib(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bench-lib-") as tmp:
            lib = await asyncio.to_thread(write_lib, Path(tmp))
            await self.upload_dir(lib, LIB_DIR)

    async def _attach_network_policy(self, policy: dict, job: dict) -> None:
        """Rattache la NetworkPolicy au Job (ownerReferences) : le ramasse-miettes la supprime
        avec lui (TTL), meme si ce processus meurt. Best effort : stop() la supprime aussi."""
        uid = (job.get("metadata") or {}).get("uid")
        if not uid:
            return
        owned = json.loads(json.dumps(policy))
        owned["metadata"]["ownerReferences"] = [
            {"apiVersion": "batch/v1", "kind": "Job", "name": self._job_name, "uid": uid}]
        try:
            await asyncio.to_thread(kubectl_apply, owned)
        except RuntimeError as e:
            self.logger.warning(f"NetworkPolicy {self._job_name} non rattachee au Job : {e}")

    async def _check_network_enforced(self) -> None:
        """Dans CHAQUE pod restreint, avant toute commande de l'essai : l'API Kubernetes doit
        etre injoignable. Ouverte, on resonde (politique pas encore programmee) jusqu'a
        NETWORK_ENFORCE_DEADLINE_S ; toujours ouverte ensuite, la NetworkPolicy n'est pas
        appliquee : arret de cet essai et de tous les suivants (fail closed), plutot qu'un
        agent au reseau ouvert."""
        cls = type(self)
        t0 = time.monotonic()
        probes = 0
        while True:
            probes += 1
            res = await self.exec(NETWORK_PROBE, cwd="/", timeout_sec=30)
            out = (res.stdout or "").strip()
            if out.startswith("FERME"):
                if probes > 1 or not cls._network_verified:
                    self.logger.info(f"NetworkPolicy appliquee ({out}) : {probes} sonde(s), "
                                     f"{time.monotonic() - t0:.1f} s")
                cls._network_verified = True
                return
            if time.monotonic() - t0 >= NETWORK_ENFORCE_DEADLINE_S:
                break
            await asyncio.sleep(NETWORK_RETRY_S)
        cls._network_broken = (f"NetworkPolicy non appliquee par le cluster : depuis le pod "
                               f"{self._pod_name}, {out or (res.stderr or '').strip()[:200]} "
                               f"apres {probes} sonde(s) en {time.monotonic() - t0:.0f} s")
        await self.stop(delete=True)
        raise BenchNetworkNotEnforcedError(cls._network_broken)

    async def _delete_network_policy(self) -> None:
        if not self._has_network_policy:
            return
        await asyncio.to_thread(kubectl_delete, "networkpolicy", self._job_name,
                                self._namespace)
        self._has_network_policy = False

    async def stop(self, delete: bool):
        if not delete:
            return
        await self._record_container_death()
        await self._delete_job()
        await self._delete_network_policy()

    async def _record_container_death(self) -> None:
        """Conteneur mort en cours d'essai (OOM : avec cgroup v2 Kubernetes tue tout le
        conteneur, `sleep` compris - constate en phase 6) : garder la raison donnee par
        Kubernetes AVANT de supprimer le Job, qui l'efface. Rien si le pod est sain."""
        if not self._pod_name:
            return
        try:
            rc, out, _ = await self._run(["kubectl", "get", "pod", self._pod_name, "-n",
                                          self._namespace, "-o", "json"], timeout_sec=30)
            if rc != 0:
                return
            pod = json.loads(out)
            dead = [(c.get("name"), c["state"]["terminated"])
                    for c in pod.get("status", {}).get("containerStatuses", [])
                    if (c.get("state") or {}).get("terminated")]
            if not dead:
                return
            # qos : un pod Burstable est la premiere victime d'un OOM du NOEUD, un Guaranteed
            # (requests = limits) non ; distingue les deux causes d'un `OOMKilled` (phase 6)
            lines = [(f"pod={self._pod_name} phase={pod['status'].get('phase')} "
                      f"node={pod.get('spec', {}).get('nodeName')} "
                      f"qos={pod['status'].get('qosClass')}")]
            lines += [f"conteneur {name} termine : reason={t.get('reason')} "
                      f"exitCode={t.get('exitCode')} startedAt={t.get('startedAt')} "
                      f"finishedAt={t.get('finishedAt')} message={t.get('message') or ''}"
                      for name, t in dead]
            self._failure_report_path().write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.logger.warning("; ".join(lines))
        except Exception as e:  # noqa: BLE001 - diagnostic best-effort, ne bloque pas l'arret
            self.logger.warning(f"etat du pod non lu : {e!r}")

    # ------------------------------------------------------------------ exec
    def _exec_argv(self, *remote: str, stdin: bool = True) -> list[str]:
        if not self._pod_name:
            raise RuntimeError("sandbox non demarre (pas de pod)")
        argv = ["kubectl", "exec"]
        if stdin:
            argv.append("-i")
        return [*argv, self._pod_name, "-n", self._namespace, "-c", "cell", "--", *remote]

    async def _run(self, argv: list[str], *, stdin: bytes | None = None,
                   timeout_sec: float | None = None) -> tuple[int, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout_sec)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            raise
        return proc.returncode if proc.returncode is not None else -1, out, err

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        # `user` ignore : pod mono-utilisateur (uid de l'image), cf. docstring du module.
        # Les cles de l'agent arrivent ici (env scope de Harbor, cf. _merge_env), jamais ailleurs.
        image = self.image if self.role != ROLE_AGENT else None
        merged_env = {**bench_env(role=self.role, workdir=self.task_env_config.workdir or "/",
                                  image=image),
                      **(self._merge_env(env) or {})}
        script = build_exec_script(command, env=merged_env,
                                   cwd=cwd or self.task_env_config.workdir)
        token = secrets.token_hex(8)
        argv = self._exec_argv("sh", "-c", _REMOTE_WRAPPER, "bench-exec", token)
        try:
            rc, out, err = await self._run(argv, stdin=script.encode(), timeout_sec=timeout_sec)
        except (TimeoutError, asyncio.CancelledError):
            await self._kill_remote_exec(token)
            raise
        return ExecResult(stdout=out.decode(errors="replace"),
                          stderr=err.decode(errors="replace"), return_code=rc)

    async def _kill_remote_exec(self, token: str) -> None:
        """Tue le groupe de processus d'un exec() (arreter `kubectl exec` cote client ne tue
        pas le processus distant). Protege de l'annulation en cours."""
        if not self._pod_name:
            return
        argv = self._exec_argv("sh", "-c", _REMOTE_KILL, "bench-kill", token, stdin=False)
        try:
            await asyncio.shield(self._run(argv, timeout_sec=30))
        except Exception as e:  # noqa: BLE001 - best-effort : le pod sera supprime de toute facon
            self.logger.warning(f"arret du processus distant impossible : {e!r}")

    # ------------------------------------------------------------------ transferts
    async def upload_file(self, source_path: Path | str, target_path: str):
        data = Path(source_path).read_bytes()
        target = shlex.quote(target_path)
        parent = shlex.quote(str(PurePosixPath(target_path).parent))
        rc, _, err = await self._run(
            self._exec_argv("sh", "-c", f"mkdir -p {parent} && cat > {target}"),
            stdin=data, timeout_sec=300)
        if rc != 0:
            raise RuntimeError(f"upload_file {target_path} : {err.decode(errors='replace')}")

    async def upload_dir(self, source_dir: Path | str, target_dir: str):
        buf = io.BytesIO()
        src = Path(source_dir)

        def _pack() -> bytes:
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                for child in sorted(src.iterdir()):
                    tf.add(child, arcname=child.name)
            return buf.getvalue()

        payload = await asyncio.to_thread(_pack)
        target = shlex.quote(target_dir)
        rc, _, err = await self._run(
            self._exec_argv("sh", "-c", f"mkdir -p {target} && tar -C {target} -xzf -"),
            stdin=payload, timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"upload_dir {target_dir} : {err.decode(errors='replace')}")

    async def download_file(self, source_path: str, target_path: Path | str):
        rc, out, err = await self._run(
            self._exec_argv("cat", "--", source_path, stdin=False), timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"download_file {source_path} : {err.decode(errors='replace')}")
        target = Path(target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(out)

    async def download_dir(self, source_dir: str, target_dir: Path | str):
        rc, out, err = await self._run(
            self._exec_argv("tar", "-C", source_dir, "-czf", "-", ".", stdin=False),
            timeout_sec=600)
        if rc != 0:
            raise RuntimeError(f"download_dir {source_dir} : {err.decode(errors='replace')}")
        target = Path(target_dir)
        target.mkdir(parents=True, exist_ok=True)

        def _extract():
            with tarfile.open(fileobj=io.BytesIO(out), mode="r:gz") as tf:
                tf.extractall(target, filter="data")

        await asyncio.to_thread(_extract)

