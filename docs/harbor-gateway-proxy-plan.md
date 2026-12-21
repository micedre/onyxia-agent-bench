# Plan — mandataire du modèle par campagne (isoler les pods d'essai de l'ingress partagé)

## Contexte

Les pods d'essai sont restreints par une NetworkPolicy par pod (phase 8,
`docs/harbor-network-rebaseline-plan.md`). Le pod agent ne sort que vers le DNS et l'hôte de la
passerelle du modèle, le pod verifier nulle part. Calico applique ces politiques par IP
(`ipBlock`). Or la passerelle `llm.lab.sspcloud.fr` a les mêmes IP que l'ingress de toute la
plateforme (192.168.253.151/.152). Ouvrir ces IP à l'agent lui ouvrait donc, par en-tête `Host`,
tous les services derrière l'ingress : Keycloak (`auth.lab.sspcloud.fr`), l'API Onyxia, MLflow,
MinIO, Vault, l'administration d'Open WebUI. L'écart avait été accepté le 2026-12-18. Une campagne
suivante a montré un agent deepseek qui, faute de cible utile dans sa tâche, tentait des connexions
et des inscriptions en boucle sur la plateforme.

Deux problèmes :

1. **Surface.** Un filtrage par IP ne distingue pas la passerelle des autres hôtes de l'ingress.
2. **Clé.** La clé de la passerelle (`OPENCODE_ONYXIA_API_KEY`) était dans l'environnement des
   exec de l'agent, en clair. Elle a un périmètre d'administration sur Open WebUI.

**But.** Le pod agent (a) ne joint que l'API du modèle, jamais les autres services de l'ingress,
et (b) ne détient jamais la vraie clé.

## Options écartées

- **NVIDIA OpenShell** : même principe (politique L7, identifiants gardés par un pod
  superviseur). Il faut les CRD et le contrôleur Agent Sandbox (portée cluster), plus un
  ClusterRole : seuls les administrateurs de SSP Cloud peuvent les installer. Il remplacerait aussi
  notre environnement Harbor.
- **`agent-session` d'onyxia-terminal** : outil interactif. Utilisateur séparé, Landlock et
  tinyproxy dans le même pod que l'agent : la vraie clé resterait dans le pod d'essai, et le
  filtrage se fait par port. On reprend son motif nginx qui injecte la clé, mais dans un pod à
  part.
- **Mandataire permanent déployé à la main** (version précédente de ce plan) : remplacé par un
  daemon Argo par campagne, qui ne demande aucun droit de plus.

## Approche retenue

**Mandataire = étape daemon du workflow** (`argo/harbor-workflowtemplate.yaml`). Le point d'entrée
`campaign` enchaîne trois étapes : `proxy-policy`, puis `model-proxy`, puis `benchmark`.

- **`proxy-policy`** (template `resource`, `setOwnerReference`) crée la NetworkPolicy du
  mandataire.
  - Elle sélectionne `bench/role=model-proxy` + `workflows.argoproj.io/workflow=<workflow>`.
  - En entrée, sur 8080 seulement : les pods `app=onyxia-agent-bench,bench/role=agent` et les pods
    du workflow (le pré-contrôle de l'orchestrateur).
  - Aucune règle de sortie : le mandataire ne joint que l'amont écrit dans sa config.
- **`model-proxy`** est un daemon `nginxinc/nginx-unprivileged` (paramètre `proxy_image`), non
  root, à système de fichiers en lecture seule.
  - Il lit l'URL et la clé dans le Secret (`secretKeyRef`, résolu par le kubelet) : fournisseur
    `custom` si `model` commence par `custom/`, sinon `onyxia`.
  - Il valide ces valeurs, qui ne doivent pas pouvoir casser la config nginx, puis écrit cette
    config :
    - `GET /v1/models` et `POST /v1/chat/completions` → `<chemin amont>/models` et
      `/chat/completions` ;
    - 404 partout ailleurs ;
    - amont fixe (`Host`, SNI, certificat vérifié) ;
    - `Authorization`, `X-API-Key` et `Cookie` entrants effacés, puis la vraie clé ajoutée ;
    - pas de mise en tampon (streaming), délais de 900 s, corps jusqu'à 32 Mo ;
    - journal sans en-têtes.
  - Sans URL ni clé (run `claude`), il rend 503.
  - Sa sonde `/healthz` fait attendre Argo. Argo l'arrête après le banc.
- **`benchmark`** reçoit `BENCH_MODEL_PROXY_URL=http://{{steps.model-proxy.ip}}:8080/v1` et
  `BENCH_MODEL_PROXY_SELECTOR`, et refuse de partir sans IP.

**Banc.**

- **`bench/jobgen.py`** : `model_proxy()` et `parse_selector()` lisent l'URL et le selecteur
  (arguments, ou `BENCH_MODEL_PROXY_*`). Pour opencode derrière le mandataire :
  - `agents[].env` contient des valeurs littérales, l'URL du mandataire et la clé bidon
    `PROXY_DUMMY_KEY` (`bench/agents.py`) ;
  - `extra_allowed_hosts` = l'hôte du mandataire ;
  - les kwargs du sandbox reçoivent `model_proxy_host`, `_selector` et `_port`.
  Un job opencode k8s sans mandataire est refusé (fail closed). Le sandbox local et Claude ne
  changent pas.
- **`bench/cli.py`** : `bench job --model-proxy-url --model-proxy-selector`. L'avertissement « à
  exporter » ne porte que sur les gabarits `${NOM}`.
- **`bench/sandbox_k8s.py`** : si l'hôte du mandataire est dans la liste blanche, la politique
  du pod émet à sa place une règle `podSelector` sur ses labels et son seul port, sans résolution
  DNS ni `ipBlock`. Le DNS et le verifier sans réseau ne changent pas.
- **`bench/agents.py`** : le pré-contrôle passe par le mandataire avec la clé bidon. Un 401/403
  indique alors la clé du Secret.
- **`scripts/network_audit.py`** : nouveaux drapeaux `identifiants` (connexion, inscription ou
  jeton Keycloak/Open WebUI, mot de passe dans une commande ou un script écrit), `admin`
  (endpoints d'administration) et `ingress` (hôte `*.sspcloud.fr` visé).

**RBAC** : inchangé. Argo crée le pod du daemon, le kubelet résout le Secret, et la NetworkPolicy
relève du droit `networkpolicies` déjà accordé.

## Vérification

- **Unitaire** :
  - `tests/test_harbor_sandbox_k8s.py` : règle `podSelector` et aucun `ipBlock` vers l'ingress ;
  - `tests/test_harbor_pipeline.py` : env littéral et clé bidon, refus sans mandataire ;
  - `tests/test_argo_workflow.py` : étapes, politique, Secret, script du mandataire exécuté avec
    un nginx simulé, refus des valeurs qui casseraient la config ;
  - `tests/test_network_audit.py`.
- **Cluster, mandataire seul** : `nginx -t` dans l'image ; via le mandataire, `/v1/models` et une
  complétion courte répondent ; les autres chemins, les autres méthodes et les autres `Host` ne
  sont pas relayés.
- **Cluster, campagne de contrôle** (t03 + t10, C0/C4, 1 seed, `deepseek-4-1-flash`) :
  - pré-contrôle via le mandataire ;
  - depuis un pod agent, `auth.lab.sspcloud.fr`, `llm.lab.sspcloud.fr` et l'API k8s sont fermés ;
  - environnement de l'agent sans la vraie clé ;
  - rien ne reste en fin de workflow ;
  - `network_audit.py` : zéro tentative d'identifiants.
- **Puis** la campagne des 4 modèles (étape 11 de `docs/harbor-network-rebaseline-plan.md`).

## Hors du code (utilisateur)

- Changer la clé de la passerelle et utiliser une clé **sans périmètre d'administration** Open
  WebUI pour le banc.
- Demander aux administrateurs de SSP Cloud si l'agent a réellement créé un compte, et le faire
  supprimer le cas échéant.

## Journal

**2026-12-21, implémentation.** Code et tests unitaires (voir « Approche retenue »). La suite
complète n'a que deux échecs, sans lien avec ce changement :

- `test_t07_frontmatter_and_layer_template_ignored` échoue aussi à `71608f2` (rendu Quarto dans
  cet environnement) ;
- `test_env_extra_reaches_the_child_without_touching_os_environ` passe quand on le relance
  (instable sous charge).

Ruff au niveau de base ; `bench task sync --check` : 0 écart.

**2026-12-21, mandataire seul sur le cluster.** Pod jetable bâti sur le conteneur exact du
template (Secret réel, `nginxinc/nginx-unprivileged:1.30.6-alpine`), interrogé depuis le pod de
dev, puis supprimé.

- `nginx -t` passe, sonde `/healthz` prête en ~10 s.
- Relayé :
  - `GET /v1/models` avec la clé bidon : 200, 33 modèles dont `qwen4-35b-moe` ;
  - avec `Host: auth.lab.sspcloud.fr` : 200 aussi, donc toujours la passerelle (amont fixe) ;
  - `POST /v1/chat/completions` en streaming, avec `Authorization: Bearer garbage` : flux SSE du
    modèle ;
  - pré-contrôle du banc (`check_opencode`, clé bidon) : « passerelle OK ».
- Non relayé :
  - 404 : `/api/v1/auths/admin/config`, `/realms/sspcloud/login-actions/registration`, `/`,
    `/v1/models/x`, et `/v1/models/../../api/v1/auths/admin/config` (normalisé par nginx) ;
  - 403 : `POST /v1/models`, `GET /v1/chat/completions`.
- Journal : une ligne par requête (méthode, chemin, statut, durée), aucune clé.
- Template et NetworkPolicy du mandataire validés par `kubectl apply --dry-run=server`.

**Reste à faire** : pousser la branche, réappliquer le template, puis lancer la campagne de
contrôle (voir « Vérification »).
