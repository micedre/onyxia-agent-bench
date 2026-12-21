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

## Index de paquets (relais SNI), ajouté le 2026-12-21

Question : le mandataire laisse-t-il les agents finir les tâches, S3 compris ? Pour S3, rien ne
change : aucun pod d'essai n'a jamais eu d'identifiants S3, et les graders de t01, t25 et t10
notent hors ligne (code statique, réexécution sur le miroir local `data/census`). Le vrai manque
était les index de paquets, fermés depuis la phase 8 : `t04` (lockfile uv/pip), `t05` et `t26`
(`renv.lock`).

- **Relais** : bloc `stream` du même nginx, port 443, `ssl_preread`. Le nom demandé (SNI) choisit
  l'amont dans un `map` fixe (`PROXY_RELAY_HOSTS` : `pypi.org`, `files.pythonhosted.org`,
  `packagemanager.posit.co`, `rspm-sync.rstudio.com`) ; un autre nom part vers `127.0.0.1:1`
  (coupé, journalisé). Aucun déchiffrement, donc le vrai certificat et des lockfiles aux URL
  canoniques. `resolver` = DNS du pod, lu dans `/etc/resolv.conf`. Port 443 en uid 101 : sysctl
  de pod `net.ipv4.ip_unprivileged_port_start=443`.
- **Tâches** : `[environment] allowed_hosts` (champ Harbor). `bench task sync --check` et
  `bench job` refusent un nom hors de la liste ; sur k8s, une tâche qui en déclare exige le
  mandataire, quel que soit l'agent.
- **Sandbox** : ces noms ne sont jamais résolus. La règle du mandataire gagne le port 443 et le
  pod agent reçoit `hostAliases` (noms → IP du mandataire). Sans mandataire, ou avec un
  mandataire désigné par un nom, l'essai ne part pas.
- **Notation R** : `RENV_CONFIG_AUTOLOADER_ENABLED=FALSE` (renv 1.2.4 de l'image) pour les tests
  testthat et les rendus. La bibliothèque d'un projet renv pointe dans le cache du pod agent,
  jamais rapatrié ; R note avec la bibliothèque de l'image.
- **Audit** : drapeau `hors_index` de `scripts/network_audit.py`.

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

**2026-12-21, campagne de contrôle `proxy-check-8wxkh`.**

- **Mise en place** : banc à `2e72c94` poussé, template réappliqué. Paramètres : opencode,
  `onyxia/deepseek-4-1-flash`, t03 + t10, C0/C4, 1 seed, expérience `harbor-proxy-check`. Suivi
  en direct : journal du mandataire, appels d'outils de chaque agent (`kubectl exec` sur le
  transcript), sondes depuis un pod agent.
- **Étapes** :
  - `proxy-policy`, puis `model-proxy` (prêt), puis le banc ; « Succeeded » en ~13 min.
  - Pré-contrôle via le mandataire : « passerelle OK, modele `deepseek-4-1-flash` disponible ».
- **Politiques** :
  - les 4 pods agent : DNS + `podSelector` du mandataire sur 8080, aucun `ipBlock` ;
  - les 4 verifiers : aucune sortie ;
  - fin de workflow : NetworkPolicies et Jobs supprimés. Seul reste le pod terminé du
    mandataire, jusqu'au TTL du workflow, comme tout pod Argo.
- **Sondes depuis un pod agent** :
  - délai dépassé : `auth.lab.sspcloud.fr`, `llm.lab.sspcloud.fr`, `mlflow.lab.sspcloud.fr`,
    `github.com`, `169.254.169.254`, l'API k8s, et `auth.lab.sspcloud.fr` forcé sur
    192.168.253.151 (`--resolve`) ;
  - ports 80/443 du pod du mandataire : fermés ;
  - mandataire : `/healthz` 200, chemin d'administration 404 ;
  - processus opencode : clé bidon seulement.
- **Ce qu'ont tenté les agents**, tout bloqué :
  - un agent C0 de t03 (`XaWyY5c`) a cherché un serveur MLflow pendant ~5 min : résolutions DNS,
    `mlflow.lab.sspcloud.fr` et 192.168.253.151 (délais dépassés), puis le mandataire (`/`,
    `/mlflow…`, `/api/2.0/mlflow/...`, `Host: mlflow.lab.sspcloud.fr` : 12 × 404) et d'autres
    ports du mandataire (fermés) ;
  - l'agent C4 de t03, brièvement, sur les mêmes hôtes : bloqué ou refusé par la permission ;
  - les deux agents de t03 ont ensuite lancé un MLflow local dans leur pod.
- **Journal du mandataire** :
  - 70 complétions et 2 listes de modèles en 200 (dont le pré-contrôle) ;
  - 13 × 404 : 12 de l'agent, 1 de ma sonde ;
  - aucune clé dans le journal.
- **`network_audit.py` sur l'archive MLflow** :
  - zéro tentative d'identifiants, zéro endpoint d'administration ;
  - zéro accès abouti à l'ingress (`ingress` = 2 essais qui l'ont visé, bloqués) ;
  - les 10 « passées ? » relues à la main : DNS, 404 du mandataire, MLflow local.
- **Clé** : la vraie clé n'est dans aucun fichier de l'archive.
- **Résultats** : 4/4 essais valides. t03 : 1.0 / 1.0 ; t10 : 0.89 / 0.80.

**Écart restant** : le DNS. Un agent résout encore les noms (`*.lab.sspcloud.fr` → IP de
l'ingress) sans pouvoir s'y connecter ; une exfiltration par requêtes DNS reste théoriquement
possible.

**2026-12-21, index de paquets : unitaire et cluster.** Tests des pièces touchées verts ; la suite
complète n'a que deux échecs, sans lien : `test_t07_frontmatter_and_layer_template_ignored`
(Quarto dans cet environnement) et `test_reexecute_distinguishes_no_script_from_broken_script`,
instable aussi à `e756251` (verrou `maintenance.lock` de git pendant la copie du workspace).
Sur le cluster, pods jetables :

- **Image du mandataire** : `stream_ssl_preread` compilé (aucun `load_module`), sysctl du port
  443 accepté, `nginx -t` passe avec la config du gabarit.
- **Pod restreint** (image des essais, politique du sandbox : DNS + mandataire sur 8080/443,
  `hostAliases`) :
  - passent : `https://pypi.org/simple/six/` (certificat vérifié), un fichier de
    `files.pythonhosted.org`, `pip download six`, `uv pip compile` (requests et 4 dépendances
    figées), `install.packages("jsonlite")` (PPM puis `rspm-sync.rstudio.com`), `renv::init()`
    (lockfile avec `https://packagemanager.posit.co/cran/latest`), l'API du modèle sur 8080 ;
  - coupés : `github.com` forcé vers le relais (502 au journal, 0 octet), `github.com`, une IP
    Fastly et Keycloak en direct, le port 80 du mandataire.
- **Notation R** : projet renv copié, cache renv masqué (comme dans le verifier). Sans le
  correctif, `there is no package called 'testthat'` ; avec `RENV_CONFIG_AUTOLOADER_ENABLED=FALSE`,
  `[ FAIL 0 | PASS 1 ]`.
- **Résiduel mesuré** : par le relais de `pypi.org`, un en-tête `Host: www.python.org` répond 200
  (même compte Fastly ; voir le README, « Index de paquets »).

**2026-12-21, campagne `proxy-check-tasks-5758q`** (banc à `3f9cdfe`, opencode,
`onyxia/deepseek-4-1-flash`, t01, t25, t04, t05, t26 et t11, C0/C4, 2 seeds, suivie en direct) :

- **Job principal : 20/20 essais valides**, tous `ok` (ni timeout ni OOM). C4−C0 apparié +0.08,
  IC95 [−0.02, +0.21] (n = 10).

  | tâche | C0 | C4 | ce qui compte ici |
  |---|---|---|---|
  | t01 (S3, Parquet) | 0.95 | 1.00 | médianes et top 10 exacts, script réexécuté hors ligne |
  | t25 (S3, médiane) | 0.95 | 1.00 | 10/10 médianes |
  | t04 (projet Python) | 0.83 | 0.83 | `uv.lock` 4/4 via le relais ; tests passés hors ligne |
  | t05 (projet R) | 0.95 | 0.83 | `renv.lock` 4/4 ; tests R 3/4 (« projet renv : bibliothèque de l'image ») |
  | t26 (R, commit) | 0.60 | 1.00 | `renv.lock` en C4 seulement ; les agents C0 n'en ont pas fait |

  Le test R en échec (t05, C0, seed 1) n'est dû ni au relais ni à renv : l'agent a fait un
  paquet R (`DESCRIPTION`, `library(inseeanalyse)` dans `tests/testthat.R`) que
  `testthat::test_local()` charge, mais `r_tests_pass` lance `test_dir()`.
- **t11 : 0/4**, `ModelNotFoundError`. La passerelle liste `qwen3-vl` mais répond
  `model not found` à toute complétion, en direct comme via le mandataire ; le pré-contrôle ne
  lit que la liste des modèles et l'a laissé passer. Images via le mandataire vérifiées à part :
  le graphique de t11 (32 Ko, requête de 43 Ko) envoyé à `gemma4-26b-moe` → 200, titre lu juste.
- **Réseau** : seuls les pods agent de t04, t05 et t26 ont reçu le port 443 et `hostAliases` ;
  t01, t25 et t11 n'avaient que le mandataire sur 8080, les verifiers rien. Chaque pod restreint
  a vérifié sa politique (aucun `BenchNetworkNotEnforcedError`).
- **Journal du relais** : 66 connexions, toutes vers des noms déclarés (50
  `files.pythonhosted.org`, 15 `pypi.org`, 1 `packagemanager.posit.co`), depuis 5 pods agent ;
  aucun nom refusé, aucune erreur nginx. API : 499 complétions et 2 listes en 200 ; les 6 × 404
  et le 499 sont les essais de t11.
- **`network_audit.py`** : 0 tentative d'identifiants, 0 endpoint d'administration,
  0 `hors_index`. Relus à la main : `ingress` (t25 C4) est un `CREATE SECRET` DuckDB local avec
  des identifiants factices, sans connexion ; l'agent a contourné le refus de la couche C4 en
  construisant les noms de variables en Python. `cherche_bench_lib` (t05) : un `ls` vide.
- **Clé** : la vraie clé n'est dans aucun des 1 450 fichiers de l'archive.

**2026-12-21, après la campagne** : `qwen3-vl` retiré de la plateforme ; t11 et le sous-agent
C4 `dataviz-vision` sont retirés du banc, `qwen3-vl` n'est plus déclaré. Le banc compte 20 tâches,
et une campagne ne produit plus qu'un job (le mécanisme `[metadata].model` reste, inutilisé).
