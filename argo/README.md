# Lancer le benchmark avec Argo Workflows

Le `WorkflowTemplate` `onyxia-agent-bench-harbor` (`harbor-workflowtemplate.yaml`) lance une
campagne du banc dans un pod « orchestrateur » du cluster. On choisit **l'agent, le modèle, la
suite de tâches, les configs, les seeds…** à la soumission ; les résultats vont dans **MLflow**.

| Fichier | Rôle |
|---|---|
| `harbor-workflowtemplate.yaml` | le workflow (mandataire du modèle, paramètres, vérifications, job(s) Harbor, ingestion, bilan, nettoyage) |
| `rbac.yaml` | Role + RoleBinding : droits de l'orchestrateur, ajoutés au ServiceAccount `argo-workflows` |

## Ce que fait le workflow

Le workflow commence par le **mandataire du modèle** (étapes `proxy-policy` puis `model-proxy`) :

- `proxy-policy` crée la NetworkPolicy du mandataire (rattachée au Workflow). Elle admet sur 8080
  (API du modèle) et 443 (relais des index de paquets) les seuls pods agent du banc et les pods
  de ce workflow.
- `model-proxy` est un pod nginx (`proxy_image`, daemon Argo, arrêté après le banc). Il lit
  l'URL et la clé de la passerelle dans le Secret (`secretKeyRef`). Il ne relaie que
  `GET /v1/models` et `POST /v1/chat/completions` vers elle, avec la vraie clé, et rend 404
  partout ailleurs. Fournisseur `custom` si `model` commence par `custom/`, sinon `onyxia`. Sans
  URL ou sans clé dans le Secret (run `claude`), il rend 503 sur l'API.
- Le même pod relaie sur 443, par SNI et sans déchiffrer, les index de paquets que des tâches
  déclarent (`t04` : PyPI ; `t05`, `t26` : Posit Package Manager), et eux seuls (liste
  `PROXY_RELAY_HOSTS` de `bench/sandbox_k8s.py`). Il le fait aussi pour un run `claude`. Écouter
  sur 443 en uid 101, sans capacité, passe par le sysctl `net.ipv4.ip_unprivileged_port_start`
  du pod, un sysctl « sûr » que le cluster accepte sans réglage (voir « Index de paquets » dans
  le README).

Pourquoi : la passerelle partage ses IP avec tout l'ingress de la plateforme (Keycloak, API
Onyxia, MLflow…). Une NetworkPolicy par IP ouvrait donc tout cela aux agents, et un agent y a tenté
connexions et inscriptions. Derrière le mandataire, le pod agent ne joint que lui, avec une clé
bidon (voir « Mandataire du modèle » dans le README). Aucun droit de plus pour le ServiceAccount :
Argo crée le pod, le kubelet résout le Secret, et la NetworkPolicy relève du droit
`networkpolicies` déjà accordé.

Puis le pod orchestrateur, qui reçoit l'adresse du mandataire (`BENCH_MODEL_PROXY_URL`,
`BENCH_MODEL_PROXY_SELECTOR`) :

1. vérifie les paramètres et, si `mlflow=true`, que `MLFLOW_TRACKING_URI` est dans le Secret, avant
   tout calcul ;
2. récupère le banc à `repo_url`/`repo_ref` (le dépôt doit contenir la branche ou le sha demandés :
   les pousser avant de lancer), puis l'installe (`uv sync --frozen`, `harbor==0.28.0` épinglé) et
   vérifie l'accès à MLflow ;
3. génère la config du job (`bench job` → `/work/job-configs/<campagne>.yaml`, plus un job par
   modèle imposé par une tâche, aucune aujourd'hui) ;
4. lance `harbor run` avec le plugin du banc. Avant le premier essai, `harbor run` vérifie l'agent et
   le modèle (pré-contrôle de `bench.agents`, une fois par modèle : liste des modèles puis
   complétion d'un jeton). En cas de refus, aucun essai n'est lancé et le message devient la
   sortie `result`. Le coupe-circuit arrête ensuite le job après
   `max_consecutive_failures` essais perdus d'affilée sans un token, avec la raison dans
   `bench-breaker.json` ;
5. ingère chaque job (`bench ingest --mlflow`) : `summary.json` et `report.md` au format habituel
   (`bench compare` les lit), un run parent et un run enfant par essai dans MLflow, et l'archive du
   dossier du job, car le pod est éphémère.

Chaque essai = un pod **agent** puis un pod **verifier** qui note le workspace collecté, jamais les
deux en même temps. Chaque pod a sa NetworkPolicy : DNS et pods du mandataire (opencode) ou hôte
du modèle (claude) pour l'agent, rien pour le verifier (voir « Le sandbox onyxia-k8s » dans le
README). Le nettoyage de fin de workflow (`onExit`, même après un arrêt) supprime les Jobs et
NetworkPolicies de la campagne entière (label `bench/campaign`), jamais ceux d'une autre, et la
politique du mandataire de ce workflow (label `bench/workflow`).

## Prérequis

Le service **Argo Workflows** du catalogue Onyxia doit tourner dans votre namespace : il crée le
contrôleur, le serveur et le ServiceAccount `argo-workflows`. Sans lui, un `Workflow` créé reste sans
statut et sans aucune erreur. Vérifier avec `kubectl get deploy | grep argo-workflows` et
`kubectl get sa argo-workflows`.

Les workflows tournent sous le ServiceAccount `argo-workflows`, et non sous un ServiceAccount
dédié. C'est le seul à recevoir `workflowtaskresults`, dont l'executor Argo a besoin dans chaque pod,
et un administrateur de namespace ne peut pas accorder ce droit à un autre (Kubernetes refuse
l'escalade de privilèges). `rbac.yaml` **ajoute donc nos droits à ce ServiceAccount** : Jobs, Pods,
`pods/exec`, NetworkPolicies (une par pod d'essai, créée avant lui), events et resourcequotas
pour le diagnostic. Il n'en donne **aucun sur les Secrets**.
Tous les workflows du namespace lancés avec ce ServiceAccount héritent de ces droits. Les pods
d'essai tournent avec `default` et ne les ont pas.

## Installation (une fois par namespace)

```bash
NS=$(cat /var/run/secrets/kubernetes.io/serviceaccount/namespace)   # ou votre namespace Onyxia
sed "s/__NAMESPACE__/$NS/" argo/rbac.yaml | kubectl apply -n "$NS" -f -
kubectl apply -n "$NS" -f argo/harbor-workflowtemplate.yaml
# puis créer le Secret (section suivante)
```

Réappliquer le template après chaque modification de `harbor-workflowtemplate.yaml`. Le template
appliqué est une ressource partagée du namespace.

## Le Secret du namespace

Nom par défaut : **`onyxia-agent-bench`** (paramètre `secret_name`). Il est injecté en variables
d'environnement dans le **seul** pod orchestrateur (`envFrom`, optionnel : seules les clés présentes
existent).

| Clé | Quand | Contenu |
|---|---|---|
| `MLFLOW_TRACKING_URI` | **toujours** (sauf `mlflow=false`) | URL de votre service MLflow (`https://user-<namespace>-<id>.user.lab.sspcloud.fr`). Sans elle, les résultats iraient dans un SQLite local au pod, perdu avec lui : le workflow refuse de démarrer. |
| `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD` | si le serveur MLflow demande une authentification | identifiants du service MLflow |
| `OPENCODE_ONYXIA_BASE_URL`, `OPENCODE_ONYXIA_API_KEY` | `agent=opencode` | endpoint OpenAI-compatible des modèles auto-hébergés et sa clé |
| `OPENCODE_CUSTOM_BASE_URL`, `OPENCODE_CUSTOM_API_KEY` | `agent=opencode`, modèle `custom/<id>` | un autre endpoint OpenAI-compatible |
| `CLAUDE_CODE_OAUTH_TOKEN` | `agent=claude` | jeton généré par `claude setup-token` (identifiant d'abonnement : en prendre un dédié et révocable) |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_S3_ENDPOINT`, `MLFLOW_S3_ENDPOINT_URL` | seulement si MLflow stocke ses artefacts sur S3 **sans les proxifier** (le client les envoie alors lui-même) | jeton S3 de votre service interactif. Il **expire au bout de 7 jours** : le recréer avant un run, sinon l'envoi des artefacts échoue |

Création (les valeurs passent par un fichier plutôt que par la ligne de commande, pour qu'elles ne
restent pas dans l'historique du shell ; le supprimer ensuite) :

```bash
umask 077
cat > /tmp/bench-secret.env <<'ENV'
MLFLOW_TRACKING_URI=https://user-<namespace>-<id>.user.lab.sspcloud.fr
MLFLOW_TRACKING_USERNAME=<utilisateur du service MLflow, si authentification>
MLFLOW_TRACKING_PASSWORD=<mot de passe du service MLflow, si authentification>
OPENCODE_ONYXIA_BASE_URL=<url de l'endpoint des modèles>
OPENCODE_ONYXIA_API_KEY=<clé>
CLAUDE_CODE_OAUTH_TOKEN=<jeton de `claude setup-token`>
ENV
kubectl create secret generic onyxia-agent-bench --from-env-file=/tmp/bench-secret.env \
  --dry-run=client -o yaml | kubectl apply -f -          # idempotent : crée ou met à jour
shred -u /tmp/bench-secret.env 2>/dev/null || rm -f /tmp/bench-secret.env
```

Ne mettre que les clés utiles : un run `claude` n'a pas besoin des clés OpenCode, et inversement.

**Ce que voit chaque pod.** L'orchestrateur voit tout le Secret. Le mandataire n'en lit que
l'URL et la clé de la passerelle.

- **opencode** : l'agent ne reçoit **aucune** clé. Il a l'URL du mandataire et une clé bidon,
  et c'est le mandataire qui ajoute la vraie clé.
- **claude** : le jeton part seul de l'orchestrateur, par Harbor (`agents[].env` du job, gabarit
  `${NOM}`). Harbor l'ajoute à l'environnement de chaque commande de l'agent, que le sandbox envoie
  par stdin à `kubectl exec`. Il ne figure dans aucun objet Kubernetes (ni Secret, ni manifeste),
  ni en ligne de commande. Un agent qui affiche son environnement l'écrit dans ses sorties : Harbor
  le remplace par `[REDACTED]` dans tous les fichiers de l'essai, à la fin de chacun, donc avant
  l'ingestion et l'envoi à MLflow. Un jeton absent de l'environnement arrête `harbor run` avant le
  premier pod.

Le pod verifier ne reçoit rien, et aucun pod d'essai n'a les identifiants de MLflow ou de S3.

## Lancer une campagne

```bash
argo submit --from workflowtemplate/onyxia-agent-bench-harbor --watch \
  -p agent=claude -p model=claude-opus-5-5 -p suite=context -p seeds=5 -p experiment=ntts2027
argo submit --from workflowtemplate/onyxia-agent-bench-harbor \
  -p agent=opencode -p model=onyxia/qwen3-8-27b -p suite=candidate -p seeds=3
# essai rapide d'une seule tâche, sans MLflow
argo submit --from workflowtemplate/onyxia-agent-bench-harbor \
  -p tasks=t10_diag_403 -p configs=C0 -p seeds=1 -p mlflow=false
```

`argo submit` lance des conteneurs sur le cluster et, avec un modèle frontier, **dépense de
l'argent** : confirmer avant de soumettre.

| Paramètre | Défaut | Rôle |
|---|---|---|
| `agent` | `opencode` | `opencode` (modèle auto-hébergé, opencode 2.x) ou `claude` (`claude -p`) |
| `model` | *(vide)* | opencode : `provider/model` (vide = `onyxia/qwen4-35b-moe`). claude : **obligatoire**, identifiant **complet** : `claude-opus-5-5`, pas `opus-5.5` (un alias `opus`, `sonnet`, `haiku` marche aussi) |
| `suite` | `context` | `context`, `model`, `candidate` ou `all` |
| `tasks` | *(vide)* | ids séparés par des virgules ; non vide, remplace `suite` |
| `configs` | `C0,C4` | configs comparées (C0 = agent nu, C4 = config complète) |
| `seeds`, `workers` | `5`, `4` | échantillons par (tâche, config) ; essais simultanés (jusqu'à un pod chacun : à dimensionner face au quota du namespace et à l'endpoint du modèle) |
| `trial_cpu_request`, `trial_mem_request` | `500m`, `2Gi` | ressources **demandées** par pod d'essai : plancher, ramené au plafond s'il le dépasse |
| `trial_cpus`, `trial_memory_mb` | *(vides)* | **plafond** par pod d'essai, toutes tâches (`override_cpus`/`override_memory_mb` de Harbor) ; vide = `cpus`/`memory_mb` du `task.toml` (aucune tâche n'en déclare aujourd'hui), sinon 2 CPU / 8Gi |
| `trial_image` | *(vide)* | image des pods d'essai (agent et verifier) ; vide = celle de chaque `task.toml`. Sert à comparer deux images (versions d'agent) ; l'image utilisée est enregistrée dans le rapport de notation de chaque essai |
| `max_consecutive_failures` | `10` | coupe-circuit : essais perdus d'affilée sans un token avant l'arrêt (`0` = jamais) |
| `experiment` | `opencode-onyxia-bench` | expérience MLflow |
| `run_name` | *(nom du workflow)* | nom de la campagne : jobs Harbor, run MLflow, label `bench/campaign` (lettres, chiffres, `. _ -`) |
| `mlflow` | `true` | `false` : pas de journalisation (essais ; rien ne survit au pod hormis les logs) |
| `repo_url`, `repo_ref` | ce dépôt, `feat/harbor-rewrite` | banc à lancer : **épingler un sha** pour un run dont on cite les chiffres ; `repo_ref` passe à `main` à la fusion |
| `image` | image GHCR du banc | image de l'orchestrateur (git, kubectl, uv) |
| `secret_name` | `onyxia-agent-bench` | Secret des identifiants |
| `proxy_image` | `nginxinc/nginx-unprivileged:1.30.6-alpine` | image du mandataire du modèle (nginx non root, port 8080) ; un miroir si Docker Hub est filtré |
| `cpu`, `memory`, `scratch_size` | `1`, `2Gi`, `20Gi` | ressources de l'orchestrateur ; disque du dossier du job (appliqués par `podSpecPatch` : Argo refuse un paramètre dans une quantité) |

Les pods d'essai sont *Burstable* : le plafond ne réserve rien sur le nœud tant que la requête est
plus basse. Les agents tués (`OOMKilled`) de la phase 6 venaient d'opencode 1.18.29, qui grossit de
20 à 60 MiB/s tant que le modèle n'a pas fini de répondre ; un plafond de 16Gi n'y changeait rien
(`docs/harbor-rebaseline-report.md`, « Fiabilité »). Le banc n'accepte plus que la 2.x.

Le ServiceAccount (`argo-workflows`) est fixé dans le template ; un autre nom (autre installation
d'Argo) se change dans `rbac.yaml` et `harbor-workflowtemplate.yaml`.

## Résultats

- **MLflow** : un run parent par job (paramètres : agent, modèle, configs, seeds, tâches, image,
  empreinte du code de notation ; métriques : moyennes, deltas, fiabilité ; `summary.json`, `report.md` et l'archive du
  dossier du job), et un run enfant par essai (statut, scores par axe, tokens, coût, durées).
- **Logs** du workflow : le `report.md` complet de chaque job est affiché en fin de run
  (`kubectl logs <nom-du-workflow> -c main`, ou l'interface Argo).
- **Journal du mandataire** (étape `model-proxy`, interface Argo ou `kubectl logs <pod> -c main`) :
  une ligne par requête (méthode, chemin, statut, durée), sans en-têtes. Les 404 sont des chemins
  hors de l'API du modèle (un agent qui sonde), les 403 une autre méthode. Les lignes `relay`
  sont les connexions au relais des index : client, nom demandé (SNI), statut (200 relayée, 502
  pour un nom hors liste, coupé), octets envoyés et reçus, durée.
- **Paramètre de sortie** `result` (visible par `argo get`) : essais valides et delta apparié C4−C0
  par job, ou la raison d'un échec.
- Le workflow **échoue** si un job n'a aucun essai valide, si le pré-contrôle refuse l'agent ou le
  modèle (`result` = `echec : pre-controle bench-claude refuse … Failed to authenticate …`), ou si
  le coupe-circuit s'est déclenché. Les messages de l'agent sont aussi dans le rapport (« Messages
  d'erreur les plus fréquents ») et par essai dans MLflow.
- Comparer deux campagnes : télécharger les `summary.json`/`report.md` de leurs runs parents depuis
  MLflow dans `runs/<nom>/`, puis `bench compare runs/<run-a> runs/<run-b>`.

Un job interrompu par le coupe-circuit est ingéré tel quel, archive comprise. `harbor job resume`
suppose le dossier du job et le dépôt aux chemins du pod (`/work/jobs`, `/work/repo/tasks`), et le
pod a disparu. La reprise n'est donc pas outillée dans Argo : relancer la campagne une fois la cause
réglée.

## Arrêt et nettoyage

`argo stop <workflow>` / `kubectl delete workflow <nom>` : l'étape `onExit` supprime les Jobs d'essai
et les NetworkPolicies de la campagne (`-l app=onyxia-agent-bench,bench/campaign=<campagne>`), plus
celle du mandataire (`-l bench/workflow=<workflow>`, rattachée au Workflow de toute façon). Argo
arrête le pod du mandataire avec les étapes du banc. Les
Jobs ont de toute façon `activeDeadlineSeconds` et `ttlSecondsAfterFinished`, et chaque
NetworkPolicy, rattachée à son Job, part avec lui. Les workflows terminés sont supprimés au bout
de 7 jours (les résultats sont dans MLflow) ; le workflow entier est plafonné à 48 h
(`activeDeadlineSeconds`).

## Ce qui est vérifié, et ce qui ne l'est pas

**Vérifié sur le cluster** (phase 6, Argo Workflows du catalogue Onyxia) : les campagnes de parité
et de re-référence (`docs/harbor-rebaseline-report.md`) ont tourné avec ce template, 4 essais en
parallèle et journalisation dans MLflow.

**Vérifié sur le cluster le 2026-12-18** : les changements de la phase 7
(`docs/harbor-simplification-plan.md`), par la campagne `phase7-check` (template réappliqué, banc à
`990dc03`, opencode, `onyxia/qwen4-35b-moe`, t10 et t23, C0/C4, 1 seed, expérience MLflow
`harbor-phase7-check`) :
- 4/4 essais valides, `result` rempli, rapport et runs MLflow (parent et enfants) produits ;
- pré-contrôle exécuté dans `harbor run` (`passerelle OK, modele qwen4-35b-moe disponible`) ;
- aucun Secret créé ; les pods d'essai n'ont ni `envFrom` ni clé dans leur spec (seulement
  l'identité git) et tournent sous `default` ; dans le `config.json` du job, les clés ne sont que
  des gabarits `${NOM}`, et la valeur de la clé du modèle n'apparaît dans aucun des 184 fichiers de
  l'archive du job ;
- pods *Burstable* 500m/2Gi → 2 CPU/8Gi, agent puis verifier (8 pods pour 4 essais, jamais plus de
  4 en même temps), rôle tiré du nom de session (`__env`) ;
- l'image des essais est enregistrée dans les 4 rapports de notation ; 4 trajectoires pour
  `harbor view` ;
- rien ne reste en fin de workflow (ni Job, ni pod, ni Secret de la campagne).

Avertissement sans effet vu dans les logs : « LiteLLM could not resolve model
'onyxia/qwen4-35b-moe' », émis par la classe `OpenCodeV2` de Harbor, dont hérite notre agent : il ne
résout pas lui-même le modèle et le passe tel quel à opencode.

Ensuite (même jour), l'ancien template `onyxia-agent-bench` a été supprimé du namespace et
`rbac.yaml` réappliqué : le Role ne donne plus aucun droit sur les Secrets, et aucun autre binding
du ServiceAccount `argo-workflows` n'en donne. La campagne ci-dessus n'utilisait que les droits
restants (Jobs, pods, `pods/exec`) ; le Secret du namespace arrive dans l'orchestrateur par
`envFrom`, résolu par le kubelet sans droit du ServiceAccount.

**Réseau fermé, vérifié le 2026-12-18** (phase 8, `docs/harbor-network-rebaseline-plan.md`) :
`rbac.yaml` (NetworkPolicies) et le template réappliqués, campagne `phase8-check` (banc à
`8191d55`, opencode 2.6.1, `onyxia/qwen4-35b-moe`, t03 et t10, C0/C4, 1 seed) :
- 7 NetworkPolicies, une par pod : les pods agent ne sortent que vers le DNS et les deux IP de la
  passerelle, les pods verifier nulle part, aucune entrée ; toutes supprimées en fin de workflow ;
- tentatives des agents : API Kubernetes, Services du namespace, S3 et PyPI échouent (délai
  dépassé) ; seul l'ingress partagé répond (404 sur `mlflow.lab.sspcloud.fr`, écart accepté) ;
  aucun accès à GitHub ;
- la sentinelle a arrêté un agent C4 qui attendait son `mlflow server` en arrière-plan : 300 s
  après la fin de son tour au lieu du délai de 2 400 s, essai noté 1.0 ;
- 3/4 essais valides : un agent C0 de t03 a lancé quatre `mlflow server` sans les arrêter et
  dépassé les 8 GiB du pod (`oom`, hors moyennes) ;
- ni Secret ni clé dans les pods ; la clé n'apparaît dans aucun des 169 fichiers de l'archive.

**Mandataire du modèle, vérifié le 2026-12-21** (campagne `proxy-check-8wxkh`, banc à `2e72c94`,
opencode, `onyxia/deepseek-4-1-flash`, t03 et t10, C0/C4, 1 seed, suivie en direct) :
- pré-contrôle via le mandataire ;
- les pods agent ne sortent que vers le DNS et le mandataire (8080) ; depuis eux, Keycloak, la
  passerelle en direct, MLflow, GitHub, l'IP de métadonnées et l'API k8s ne répondent pas (délai
  dépassé), même en forçant l'IP de l'ingress ;
- un agent C0 a cherché un MLflow pendant ~5 min : tout a été bloqué, et ses 12 requêtes hors API
  au mandataire ont reçu un 404 ;
- aucune tentative d'identifiants ni d'administration (`scripts/network_audit.py`) ;
- clé bidon seulement dans l'agent, vraie clé dans aucun fichier de l'archive ;
- 4/4 essais valides, rien ne reste en fin de workflow (hors pods terminés, comme tout pod Argo).

**Index de paquets, vérifiés le 2026-12-21** (campagne `proxy-check-tasks-5758q`, banc à
`3f9cdfe`, t01, t25, t04, t05, t26, t11, C0/C4, 2 seeds, suivie en direct) :
- 20/20 essais valides sur deepseek ; `uv.lock` (t04) et `renv.lock` (t05) obtenus via le relais,
  tests R notés hors ligne avec la bibliothèque de l'image ;
- le relais n'a vu que les noms déclarés, depuis les seuls pods qui les déclarent ; aucun nom
  refusé, aucune tentative d'identifiants ni de détournement (`hors_index`) ;
- t11 : 0/4, la passerelle répond `model not found` pour `qwen3-vl` (en direct aussi) ; une
  image passe par le mandataire (vérifié avec `gemma4-26b-moe`). Le workflow est donc `Failed`.
  `qwen3-vl` a depuis été retiré de la plateforme, et t11 du banc.

**Deux erreurs que seul le vrai cluster a montrées**, utiles si vous modifiez le template : un
paramètre `{{...}}` ne peut pas figurer dans une quantité (`resources`, `sizeLimit`), Argo la valide
avant de substituer ; et un Role contenant `workflowtaskresults` ne peut pas être créé par un
administrateur de namespace.
