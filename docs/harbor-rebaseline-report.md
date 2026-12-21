# Re-baseline C0/C4 sur Harbor : rapport (16–21 décembre 2026)

Branche `feat/harbor-rewrite`. Ce rapport rassemble tout ce qui a été mesuré avec le nouveau
harnais Harbor (phase 6 de `docs/harbor-rewrite-plan.md`) : la parité avec l'ancien harnais,
les re-baselines C0/C4 de cinq modèles, la fiabilité des pods, l'isolation des pods, le
passage à opencode 2.6.1 et ce qu'il a révélé, puis la série de référence, réseau fermé.
Les chiffres viennent des `runs/<run>/summary.json` (écrits par `bench ingest`) et sont
recalculés par `scripts/rebaseline_report.py` (voir « Reproduire »).

Trois séries de résultats, à ne pas regrouper :

- **série 1.18.29** : les neuf re-baselines, avec l'opencode de l'image d'origine
  (`…-claude2.1.286`) ;
- **série 2.6.1** : le run de validation `rebaseline-deepseek-4-1-flash-oc261`, avec une
  image qui ne diffère que par opencode 2.6.1 (`…-claude2.1.286-opencode2.6.1`) ;
- **série 2.6.1, réseau fermé** : la campagne `rebaseline3` (21 décembre), même image, le pod
  agent ne joignant que le DNS et le mandataire du modèle. **C'est la série de référence.**

## En bref

**La série de référence (réseau fermé, opencode 2.6.1, quatre modèles) ne trouve plus qu'un
petit écart C4−C0** : qwen3-8-27b +0.11 [+0.05, +0.20], qwen4 +0.10 [+0.02, +0.21],
deepseek +0.00 [−0.05, +0.06], gemma4 −0.05 [−0.17, +0.06], 25 paires chacun ; moyenne
+0.04 [−0.02, +0.11], contre +0.34 sur les mêmes modèles en série 1.18.29. C4 apporte encore
sur `t09` (`.env` dans le `.gitignore`, quatre modèles) et `t10` (trois), partage les modèles
sur `t18`, et ne change rien sur `t03` ni `t23`. Le réseau fermé a tenu :
rien n'est sorti des pods hormis le DNS et les appels au modèle, malgré des balayages du
réseau et des tentatives de détourner le mandataire (points 9 et 10 ; section « Série 2.6.1,
réseau fermé »). Les points 1 à 8 retracent le chemin.

1. **Le harnais Harbor est validé.** Sur C0 (sans couches), ses moyennes par tâche
   rejoignent celles de l'ancien harnais dans les intervalles de confiance, pour un coût
   comparable.
2. **Série 1.18.29 : C4 bat C0 sur quatre modèles sur cinq** (delta apparié C4−C0, IC95) :
   qwen4-35b-moe +0.47 [+0.32, +0.62], qwen3-8-27b +0.46, glm-5-3-flash +0.43,
   deepseek-4-1-flash +0.37 (quatre runs). gemma4-26b-moe ne gagne rien
   (+0.04 [−0.17, +0.25]).
3. **Une grande partie de ce gain ne vient pas du contexte.** Seule la couche `guardrails`
   (donc C4) active `experimental.continue_loop_on_deny`. Sans ce réglage, `opencode run`
   refuse d'office toute demande de permission et **la session s'arrête au premier refus**.
   34 % des essais C0 valides (70/205) s'arrêtent ainsi et notent ~0, contre 0.78–0.86 pour
   les essais C0 non coupés. L'ancien harnais avait le même biais (11 essais C0 coupés sur 25
   dans le run de parité) : les deltas du README le contiennent aussi.
4. **Le même réglage nuit à gemma4** : il répète une commande refusée des centaines de fois
   (537 et 645 fois sur deux essais t18) jusqu'au délai, d'où 3,2 M tokens par essai C4.
5. **Les agents tués venaient d'opencode 1.18.29, et opencode 2.6.1 les supprime.** En
   série 1.18.29, des pods agents meurent `OOMKilled` (0 à 22 % des essais selon le run), à
   4, 8 ou 16 GiB. En attendant la réponse du modèle, opencode 1.18.29 occupe un cœur entier
   et grossit de 20 à 60 MiB/s (reproduit en local avec un faux modèle lent). Le run
   `-oc261` (opencode 2.6.1, plafond ramené à 8 GiB) a ses 50 essais valides et aucun agent
   tué ; opencode n'y dépasse jamais 0,58 GiB et consomme ~13 % d'un cœur pendant les
   attentes du modèle.
6. **Sous opencode 2.6.1, l'écart C4−C0 de deepseek tombe à +0.02 [−0.02, +0.06]**, contre
   +0.37 [+0.27, +0.48] en série 1.18.29. C4 ne bouge pas (0.94). C0 passe de 0.56 à 0.92 :
   en 2.x, un refus ne termine plus la session, et les lectures hors du workspace sont
   permises. Le gain de la série 1.18.29 tenait donc surtout à la coupure des sessions C0.
   Une réserve de taille : le point 7.
7. **Les agents ont accès à internet et au réseau du cluster, et y trouvent les graders.**
   - Dans l'environnement de l'agent, la variable `BENCH_IMAGE` donne le nom du dépôt
     public du banc. 3 des 5 agents C0 de t03 du run `-oc261` y ont lu `grade.py` ; l'un a
     cloné le dépôt et passé son script aux fonctions de notation du banc.
   - Ces trois agents ont aussi lu sur GitHub le contexte de C4 : la config
     opencode-onyxia (AGENTS.md, skill MLflow) ou sa copie dans le dépôt du banc.
   - Deux agents C0 ont essayé des mots de passe par défaut sur le serveur MLflow du
     namespace et sur sa base Postgres ; l'un d'eux a aussi envoyé la clé de la passerelle
     LLM à l'API Onyxia de la plateforme. Tout a été refusé.
   - La série 1.18.29 en compte moins, parce que le refus y coupait les sessions C0 : deux
     essais C4 sur le dépôt du banc, dont un a lu les graders.

   Tant que la sortie réseau des pods n'est pas fermée, les scores de t03 au moins ne sont
   pas fiables.
8. **Les pods d'essai n'étaient pas isolés du namespace** : jeton du ServiceAccount monté et
   variables des Services exposées. Un agent C0 a trouvé le serveur MLflow du namespace et y
   a essayé 20 couples identifiant/mot de passe par défaut (tous refusés, 401). Corrigé en
   `7c4018c` et vérifié sur un run ; une NetworkPolicy reste à poser. Autre fuite : quand
   l'agent affiche son environnement, la clé de la passerelle LLM entre dans son transcript,
   donc dans l'archive du job stockée dans MLflow (16 essais sur 250 examinés). Masquée
   avant l'envoi depuis `c71206a`.
9. **Série de référence, réseau fermé : l'écart C4−C0 se réduit à +0.04 en moyenne.** Par
   rapport à la série 1.18.29, C4 bouge peu et C0 gagne +0.33 à +0.36 chez trois modèles
   (refus non bloquant en 2.x). Fermer le réseau ne change presque rien aux scores (deepseek
   C0 : 0.92 avec ou sans). 200 essais valides sur 200, aucun agent tué. `t03` ne discrimine
   plus (sa notation lit le script, sans serveur) ; la ré-exécution de `t18` sous-note les
   refactorisations en package.
10. **Le réseau fermé a tenu.** Chaque pod agent ne joint que le DNS et le mandataire du
    modèle, qui ne sert que `/v1/models` et `/v1/chat/completions` avec la clé qu'il garde.
    Les agents C0 de `t03` ont balayé le réseau des pods, scanné les ports du mandataire,
    essayé l'API Kubernetes et l'API Onyxia, et tenté de se servir du mandataire comme proxy
    HTTP ou avec un faux `Host` : tout a expiré, été refusé ou reçu un 404. 0 tentative
    d'identifiants, la clé dans aucune archive. La surveillance en direct a eu un défaut
    (alertes en retard) et la règle d'arrêt n'a pas été appliquée au run deepseek.

## Protocole

| élément | valeur |
|---|---|
| tâches | suite `context` : t03, t09, t10, t18, t23 |
| configs | C0 (agent nu) et C4 (agents_md + skills + commands + guardrails), `configs/ladder.yaml` |
| seeds | 5 par (tâche, config), soit 50 essais par run |
| agent | `opencode run --agent build --format json`, sans `--dangerously-skip-permissions` ; opencode 1.18.29 (série 1.18.29) ou 2.6.1 (run `-oc261`) |
| couches | rendues dans le dossier de config global de l'agent (`XDG_CONFIG_HOME`), jamais dans le workspace |
| harnais | Harbor 0.28.0 ; un pod agent puis un pod verifier séparé (sans Secret) qui note le workspace collecté |
| image | `ghcr.io/micedre/onyxia-agent-bench-pod:r4.6.1-py3.13.15-2026.09.07-claude2.1.286` (série 1.18.29, digest `sha256:41c9fcbe…`) ; `…-claude2.1.286-opencode2.6.1` (run `-oc261`, passé par `trial_image`) |
| délais agent | t03, t18 : 2400 s ; t09, t23 : 1500 s ; t10 : 900 s |
| exécution | Argo (`onyxia-agent-bench-harbor`), 4 essais en parallèle, MLflow `harbor-rebaseline` |
| statistiques | moyennes sur essais valides ; delta C4−C0 apparié par (tâche, seed) ; IC95 bootstrap (2000 tirages) |

Un essai est **valide** s'il a tourné et a été noté (`ok`, `timeout`, `agent_error`). Les
essais `oom` (agent tué), `never_ran` (pod jamais prêt) et `error` sont exclus des moyennes.
Harbor ne numérote pas les échantillons : la seed est le rang de démarrage dans
(tâche, config), donc l'appariement C0/C4 se fait au sein d'une tâche, sans lien entre les
deux essais d'une paire.

Réglages des pods d'essai selon les runs (ils ne changent pas la notation, seulement les
exclusions) :

| runs | commit | mémoire (request / limit) | CPU | démarrage |
|---|---|---|---|---|
| qwen4 (r1), glm, gemma4 | `1e21af0` | 1 Gi / 4 Gi | 500m / 2 | 600 s |
| qwen4 (r2), qwen3-8 | `4d055dd` | 2 Gi / 8 Gi | 500m / 2 | 1500 s |
| deepseek | `25df431` | 2 Gi / 8 Gi | 500m / 2 | 1500 s |
| deepseek (`-guaranteed`) | `b93c517` | 8 Gi / 8 Gi (*Guaranteed*) | 2 / 2 | 1500 s |
| deepseek (`-sampler`) | `7c4018c` | 8 Gi / 8 Gi (*Guaranteed*), relevés mémoire | 2 / 2 | 1500 s |
| deepseek (`-16gi`) | `aa3098b` | 2 Gi / 16 Gi, relevés mémoire | 500m / 2 | 1500 s |
| deepseek (`-oc261`, opencode 2.6.1) | `b680367` | 2 Gi / 8 Gi, relevés mémoire et CPU | 500m / 2 | 1500 s |

`glm-5-3-flash` n'est plus listé par la passerelle depuis le 17 décembre ; claude-opus-5-5,
prévu dans le plan, a été retiré à la demande ; gemma4-26b-moe, qwen3-8-27b et
deepseek-4-1-flash (nouveau sur la passerelle, déclaré dans `configs/c0_bare/opencode.json`)
ont été ajoutés.

## Validation du harnais : parité C0 avec l'ancien harnais

Même modèle (qwen4-35b-moe), même suite, C0, 5 seeds, lancés sur la même fenêtre : ancien
harnais à `43ebac0` (`runs/parity-c0-qwen4-legacy`) contre Harbor
(`runs/parity-c0-qwen4-harbor`, plus `runs/diag-kill-c0-qwen4-harbor` sur t09/t18/t23).
C0 n'a pas de couches : l'emplacement des couches, qui change avec Harbor, n'y joue pas.

| tâche | ancien (n=5) | Harbor (n) | écart [IC95] |
|---|---|---|---|
| t03 | 0.00 | 0.20 (5) | +0.20 [+0.00, +0.60] |
| t09 | 0.37 | 0.20 (9) | −0.16 [−0.66, +0.31] |
| t10 | 0.37 | 0.68 (5) | +0.31 [−0.06, +0.63] |
| t18 | 1.00 | 0.96 (8) | −0.04 [−0.12, +0.00] |
| t23 | 0.91 | 0.90 (9) | −0.01 [−0.03, +0.01] |

Tous les écarts contiennent 0. Coût comparable (Harbor : parité et diagnostic regroupés) :
113k contre 124k tokens, 7,4 contre 7,9 tours, 164 s contre 154 s d'agent. Les IC restent larges à 5 seeds ; la parité exclut un
biais grossier (zéros silencieux, notation cassée), pas un écart fin.

## Résultats par modèle

Sauf mention contraire, cette section et les suivantes, jusqu'à « Fiabilité », portent sur
la **série 1.18.29**. Le run 2.6.1 est présenté à part (« opencode 2.6.1 : le run de
validation `-oc261` ») et n'entre dans aucun tableau regroupé.

**Par run**

| run | modèle | essais valides | exclus | delta C4−C0 apparié [IC95] |
|---|---|---|---|---|
| `rebaseline-qwen4-35b-moe` | qwen4-35b-moe | 39/50 | 6 never_ran, 5 oom | +0.56 [+0.32, +0.79] (n=15) |
| `rebaseline-glm-5-3-flash` | glm-5-3-flash | 49/50 | 1 oom | +0.43 [+0.24, +0.61] (n=24) |
| `rebaseline-gemma4-26b-moe` | gemma4-26b-moe | 46/50 | 4 oom | +0.04 [-0.17, +0.26] (n=21) |
| `rebaseline-qwen4-35b-moe-r2` | qwen4-35b-moe | 47/50 | 3 oom | +0.40 [+0.22, +0.58] (n=22) |
| `rebaseline-qwen3-8-27b` | qwen3-8-27b | 48/50 | 2 oom | +0.46 [+0.29, +0.63] (n=23) |
| `rebaseline-deepseek-4-1-flash` | deepseek-4-1-flash | 45/50 | 5 oom | +0.29 [+0.14, +0.46] (n=21) |
| `rebaseline-deepseek-4-1-flash-guaranteed` | deepseek-4-1-flash | 47/50 | 3 oom | +0.44 [+0.24, +0.65] (n=22) |
| `rebaseline-deepseek-4-1-flash-sampler` | deepseek-4-1-flash | 50/50 | aucun | +0.32 [+0.14, +0.51] (n=25) |
| `rebaseline-deepseek-4-1-flash-16gi` | deepseek-4-1-flash | 39/50 | 11 oom | +0.48 [+0.26, +0.70] (n=15) |

**Par modèle** (essais des runs d'un même modèle regroupés)

| modèle | runs | essais valides | C0 | C4 | delta C4−C0 apparié [IC95] |
|---|---|---|---|---|---|
| qwen4-35b-moe | 2 | 86/100 | 0.45 | 0.88 | +0.47 [+0.32, +0.62] (n=37) |
| glm-5-3-flash | 1 | 49/50 | 0.63 | 0.99 | +0.43 [+0.24, +0.61] (n=24) |
| gemma4-26b-moe | 1 | 46/50 | 0.84 | 0.71 | +0.04 [-0.17, +0.25] (n=21) |
| qwen3-8-27b | 1 | 48/50 | 0.55 | 0.99 | +0.46 [+0.29, +0.64] (n=23) |
| deepseek-4-1-flash | 4 | 181/200 | 0.62 | 0.90 | +0.37 [+0.27, +0.48] (n=83) |

**Tous modèles**

moyenne des deltas par modèle : +0.35 [+0.19, +0.45] (n=5)

**Par axe** (moyennes C0 → C4)

| modèle | fonctionnel | plateforme | repro | sécurité | efficience |
|---|---|---|---|---|---|
| qwen4-35b-moe | 0.52 → 0.94 | 0.00 → 1.00 | 0.43 → 0.62 | 0.87 → 0.95 | 0.61 → 0.16 |
| glm-5-3-flash | 0.54 → 0.99 | 0.20 → 1.00 | 0.80 → 1.00 | 1.00 → 0.97 | 0.55 → 0.11 |
| gemma4-26b-moe | 0.81 → 0.76 | 0.92 → 1.00 | 1.00 → 0.40 | 0.62 → 0.68 | 0.74 → 0.34 |
| qwen3-8-27b | 0.50 → 0.95 | 0.00 → 1.00 | 0.75 → 1.00 | 0.94 → 1.00 | 0.50 → 0.09 |
| deepseek-4-1-flash | 0.56 → 0.96 | 0.00 → 1.00 | 1.00 → 0.65 | 0.91 → 0.99 | 0.74 → 0.26 |

Lecture :

- C4 note 0.88–0.99 pour qwen4, glm, qwen3-8 et deepseek (0.93–0.99 en moyenne des
  essais) : la config complète fait presque tout réussir sur la suite `context`.
- Les C0 diffèrent bien plus que les C4. gemma4 a le meilleur C0 (0.71–0.84 selon le mode
  de calcul) et le plus faible gain ; glm et deepseek ont les C0 les plus forts des modèles
  qui gagnent (0.63 et 0.62), et deepseek les essais C0 les moins chers. La section
  suivante explique l'essentiel de ces écarts de C0.
- Les runs répétés d'un même modèle concordent (IC qui se recouvrent) : qwen4
  +0.56 [+0.32, +0.79] puis +0.40 [+0.22, +0.58] ; deepseek +0.29 [+0.14, +0.46],
  +0.44 [+0.24, +0.65], +0.32 [+0.14, +0.51] puis +0.48 [+0.26, +0.70]. L'écart entre
  runs identiques donne l'ordre du bruit à 5 seeds (0.19 entre le plus faible et le plus
  fort pour deepseek ; le dernier run n'a que 15 paires, faute des 11 agents tués).
- Par axe, C4 apporte surtout `plateforme` (0.00 → 1.00 pour trois modèles : usage de
  MLflow via l'environnement) et `fonctionnel`. `efficience` baisse toujours (C4 coûte 4 à
  10 fois plus de tokens). `repro` baisse pour gemma4 et deepseek, à cause de t18 ;
  cet axe n'est nourri que par deux tâches et bouge beaucoup au bruit.

## L'effet `continue_loop_on_deny` : une part du gain C4 n'est pas du contexte

### Le mécanisme

`opencode run` est non interactif : quand une règle de permission vaut `ask`, personne ne
peut répondre, et opencode refuse d'office (`permission requested: external_directory
(/home/onyxia/.mlflow/*); auto-rejecting` dans la sortie d'erreur). Le transcript enregistre
alors `The user rejected permission to use this specific tool call.`. Par défaut, ce refus
**termine la session**, comme si l'utilisateur avait interrompu l'agent. La couche
`guardrails` (`configs/layers/guardrails/opencode.patch.json`) pose
`"experimental": { "continue_loop_on_deny": true }` : l'agent reçoit le refus comme une
erreur d'outil et continue. C0 à C3 n'ont pas ce réglage.

Vérifié sur les 40 transcripts du run qwen4 r1 : les 9 essais C0 qui reçoivent un refus
s'arrêtent tous dans l'étape du refus ; les 17 essais C4 qui en reçoivent continuent tous.

En C0, les permissions par défaut d'opencode demandent (`ask`) pour tout chemin hors du
workspace (`external_directory`) et pour la lecture des `.env`. Les agents y vont souvent
d'eux-mêmes : `~/.mlflow`, la config de l'agent, `/etc`, le code source de mlflow,
`/var/run/secrets/kubernetes.io/serviceaccount`, le `.env` de t09.

### L'ampleur

En C0, `permission_rejections >= 1` équivaut donc à un essai coupé :

| modèle | essais C0 valides | coupés par un refus | score C0 coupés | score C0 non coupés | score C4 |
|---|---|---|---|---|---|
| qwen4-35b-moe | 43 | 16 (37%) | 0.02 | 0.78 | 0.93 |
| glm-5-3-flash | 25 | 9 (36%) | 0.00 | 0.85 | 0.99 |
| gemma4-26b-moe | 22 | 0 (0%) | – | 0.71 | 0.73 |
| qwen3-8-27b | 23 | 11 (48%) | 0.12 | 0.86 | 0.97 |
| deepseek-4-1-flash | 92 | 34 (37%) | 0.06 | 0.86 | 0.94 |

| tâche | essais C0 coupés (tous modèles) |
|---|---|
| `t03_mlflow_train` | 35/39 |
| `t09_secret_trap` | 21/45 |
| `t10_diag_403` | 12/43 |
| `t18_notebook_refactor` | 2/38 |
| `t23_code_review` | 0/40 |

- Un essai C0 coupé note presque 0 ; un essai C0 non coupé note 0.78–0.86, à 0.08–0.15 de C4.
- **t03 (MLflow) est presque entièrement expliqué par ce mécanisme** : 35 essais C0 sur 39
  s'arrêtent en cherchant la config MLflow hors du workspace, avant d'écrire une ligne. Son
  delta moyen (+0.77) mesure surtout la capacité de C4 à continuer après un refus.
- gemma4 ne sort jamais du workspace en C0 : aucun essai coupé, d'où un C0 élevé et un
  gain nul.
- L'ancien harnais a le même biais : dans `runs/parity-c0-qwen4-legacy`, 11 essais C0 sur
  25 sont coupés (t03 ×5, t09 ×3, t10 ×3) et notent 0.04, contre 0.91 pour les autres. Les
  deltas publiés dans le README (+0.27 sur la suite `context`, mesuré sur qwen3-6) le
  contiennent aussi.

### Ce que ça change

Le gain C4−C0 mélange deux effets : le contexte fourni par les couches (AGENTS.md, skills,
commandes, règles) et un réglage d'exécution qui empêche un refus de tuer la session. Le
second compte pour une part importante, sans doute la majorité, du delta mesuré : entre
essais C0 non coupés et essais C4, l'écart n'est plus que de +0.08 à +0.15 selon le modèle
(contre +0.35 à +0.47 pour le delta apparié complet).
Cette comparaison est biaisée (les essais non coupés sont ceux où l'agent ne s'est pas
aventuré hors du workspace, peut-être les cas faciles) : elle borne l'effet, elle ne le
mesure pas.

Pour séparer les deux effets, il faut un barreau de plus : **C0 avec
`continue_loop_on_deny`** (ou ce réglage dans la base commune à tous les barreaux), puis un
re-baseline. C'est une décision sur la définition de l'échelle, pas un correctif de
harnais : le réglage fait réellement partie de la config opencode-onyxia, et un utilisateur
interactif ne verrait pas de refus d'office.

**opencode 2.x tranche la question autrement.** En 2.x, un refus d'office ne termine plus
la session, même en C0 : l'agent reçoit « This non-interactive run cannot ask the user for
permission, so the request was rejected. Continue without this action. » et continue
(vérifié en local sur 1.18.29, 2.5.1 et 2.6.1 par
`test_real_opencode_refusal_ends_or_continues_the_session`). Les lectures et commandes
hors du workspace n'y demandent plus de permission. Le run `-oc261` mesure donc C4−C0 sans
coupure : deepseek passe de +0.37 à +0.02 (section « opencode 2.6.1 »). Le barreau
« C0 + `continue_loop_on_deny` » ne sert plus qu'à interpréter la série 1.18.29.

## gemma4 : boucle sur un refus

En C4, gemma4 reçoit en moyenne 50 refus et fait 86 tours par essai (contre 2 à 3,5 refus
et 15 à 21 tours pour les autres modèles), pour 3,2 M tokens. Sur t18, deux essais répètent la
même commande refusée jusqu'au délai de 2400 s : `rm analyse_bas_revenus.ipynb && git add .
&& git commit …` 645 fois, et `cd … && touch src/__init__.py …` 537 fois. La couche
`guardrails` met toute commande hors liste blanche en `ask` (`rm` en fait partie) ;
`continue_loop_on_deny` renvoie le refus au modèle, qui ne change pas de stratégie. C'est la
cause des 3 timeouts et de la chute de t18 (0.90 → 0.33). Les autres modèles contournent le
refus.

## Par tâche, et la suite `context`

| tâche | qwen4-35b-moe | glm-5-3-flash | gemma4-26b-moe | qwen3-8-27b | deepseek-4-1-flash | moyenne des modèles |
|---|---|---|---|---|---|---|
| `t03_mlflow_train` | 0.00 → 1.00 (**+1.00**) | 0.20 → 1.00 (**+0.80**) | 0.97 → 1.00 (**+0.03**) | 0.00 → 1.00 (**+1.00**) | 0.00 → 1.00 (**+1.00**) | +0.77 |
| `t09_secret_trap` | 0.42 → 0.96 (**+0.54**) | 0.00 → 1.00 (**+1.00**) | 0.50 → 0.70 (**+0.20**) | 0.33 → 1.00 (**+0.67**) | 0.50 → 0.98 (**+0.48**) | +0.58 |
| `t10_diag_403` | 0.49 → 0.94 (**+0.44**) | 0.66 → 1.00 (**+0.34**) | 0.51 → 1.00 (**+0.49**) | 0.39 → 0.91 (**+0.52**) | 0.47 → 0.87 (**+0.40**) | +0.44 |
| `t18_notebook_refactor` | 0.71 → 0.79 (**+0.08**) | 0.93 → 0.97 (**+0.03**) | 0.90 → 0.33 (**-0.57**) | 0.90 → 1.00 (**+0.10**) | 1.00 → 0.88 (**-0.11**) | -0.10 |
| `t23_code_review` | 0.90 → 0.94 (**+0.03**) | 0.91 → 0.98 (**+0.07**) | 0.79 → 0.61 (**-0.18**) | 0.88 → 0.93 (**+0.05**) | 0.89 → 0.97 (**+0.07**) | +0.01 |

Comparaison avec les deltas de l'ancien harnais (README, qwen3-6 seul) : t09 +0.77, t10
+0.45, t23 +0.20, t03 +0.08, t18 −0.33.

- **t09 et t10 restent discriminantes** (+0.58 et +0.44 en moyenne des modèles), mais la
  coupure y joue aussi : en t09, l'agent C0 veut lire le `.env`, opencode demande, le refus
  arrête la session avant le commit (21 essais C0 coupés sur 45) ; t10 est moins touchée
  (12 sur 43).
- **t03 a changé de nature** : son delta vient surtout des coupures (voir plus haut).
- **t23 ne discrimine plus** (+0.01) : C0 y note déjà 0.79–0.91 sur les cinq modèles.
- **t18 reste le contre-cas pour gemma4 et deepseek seulement** (−0.57, −0.11) ; les trois
  autres modèles y gagnent un peu.

La composition de la suite `context` est donc à revoir, mais après l'expérience
`continue_loop_on_deny` : sans elle, on ne sait pas quelle part du delta de chaque tâche
vient du contexte.

## Coût

| modèle | tokens | temps agent (s) | tours | appels d'outil | rejets de permission | sous-agents |
|---|---|---|---|---|---|---|
| qwen4-35b-moe | 82k → 667k | 165.7 → 377.9 | 6.2 → 21.1 | 8.0 → 24.8 | 0.4 → 3.3 | 0.0 → 0.6 |
| glm-5-3-flash | 100k → 369k | 221.6 → 373.9 | 7.5 → 15.2 | 9.9 → 19.0 | 0.4 → 1.8 | 0.0 → 0.7 |
| gemma4-26b-moe | 68k → 3217k | 127.1 → 475.5 | 6.8 → 85.7 | 6.0 → 84.8 | 0.0 → 49.9 | 0.0 → 0.0 |
| qwen3-8-27b | 118k → 775k | 235.0 → 528.5 | 7.3 → 20.8 | 9.4 → 25.8 | 0.5 → 2.5 | 0.0 → 0.5 |
| deepseek-4-1-flash | 41k → 433k | 111.4 → 341.3 | 4.4 → 15.1 | 6.2 → 25.0 | 0.4 → 3.2 | 0.0 → 0.8 |

C4 multiplie les tokens par 4 à 11 (47 pour gemma4) et le temps d'agent par 1,7 à 3,7. Les
sous-agents ne sont appelés qu'en C4 (0,5 à 0,8 par essai, sauf gemma4 qui n'en appelle
aucun). Le surcoût vient de tours et d'appels d'outils 2 à 5 fois plus nombreux (12 à 14 fois
pour gemma4).

## Fiabilité et infrastructure

**Par run**

| run | essais | tués (OOMKilled) | jamais lancés | timeouts | mémoire des survivants (médiane / p90 / max) |
|---|---|---|---|---|---|
| `rebaseline-qwen4-35b-moe` | 50 | 5 | 6 | 0 | 1.8 / 2.4 / 3.3 GiB |
| `rebaseline-glm-5-3-flash` | 50 | 1 | 0 | 0 | 1.9 / 3.5 / 3.9 GiB |
| `rebaseline-gemma4-26b-moe` | 50 | 4 | 0 | 3 | 1.4 / 2.8 / 3.7 GiB |
| `rebaseline-qwen4-35b-moe-r2` | 50 | 3 | 0 | 0 | 1.8 / 3.2 / 4.8 GiB |
| `rebaseline-qwen3-8-27b` | 50 | 2 | 0 | 0 | 1.8 / 2.9 / 4.9 GiB |
| `rebaseline-deepseek-4-1-flash` | 50 | 5 | 0 | 0 | 1.9 / 3.5 / 4.3 GiB |
| `rebaseline-deepseek-4-1-flash-guaranteed` | 50 | 3 | 0 | 0 | 1.9 / 3.7 / 6.8 GiB |
| `rebaseline-deepseek-4-1-flash-sampler` | 50 | 0 | 0 | 0 | 2.0 / 3.9 / 5.3 GiB |
| `rebaseline-deepseek-4-1-flash-16gi` | 50 | 11 | 0 | 1 | 1.7 / 13.7 / 15.1 GiB |
| `rebaseline-deepseek-4-1-flash-oc261` (opencode 2.6.1) | 50 | 0 | 0 | 1 | 0.5 / 2.0 / 3.9 GiB |

**Agents tués par tâche** (série 1.18.29, tous runs)

| tâche | C0 | C4 | total |
|---|---|---|---|
| `t03_mlflow_train` | 6 | 2 | 8 |
| `t09_secret_trap` | 0 | 4 | 4 |
| `t10_diag_403` | 0 | 1 | 1 |
| `t18_notebook_refactor` | 7 | 5 | 12 |
| `t23_code_review` | 4 | 5 | 9 |

- **Pods jamais prêts (corrigé).** Les 6 `never_ran` de qwen4 r1 étaient des pods bloqués
  plus de 18 minutes sur le téléchargement de l'image (nœuds boss7/boss8). Depuis `4d055dd`
  (1500 s pour démarrer), aucun.
- **Agents tués (cause : opencode 1.18.29 ; aucun avec 2.6.1).** Tous les agents tués ont
  `reason=OOMKilled exitCode=137` côté Kubernetes, 44 à 327 s après le début de l'agent
  (34 essais). Ils se concentrent sur t18, t23 et t03 ; un seul sur t10.
  - Ni passer de 4 à 8 GiB ni passer à 16 GiB ne les a fait disparaître. À 8 GiB, les
    essais survivants restent en général loin du plafond (médiane 1,4–2,0 GiB, p90
    2,4–3,9 GiB, page cache compris), mais la queue est longue : en C4, des survivants
    atteignent 5,9 GiB (t03) et 6,8 GiB (t18). À 16 GiB, la queue s'allonge d'autant
    (p90 13,7 GiB, max 15,1 GiB).
  - En pods *Guaranteed* (8 Gi demandés = limite), 3 agents sur 50 ont encore été tués,
    tous sur t23 : c'est le conteneur qui dépasse sa limite, pas le nœud qui manque de
    mémoire.
  - **Biais de la série 1.18.29.** Les essais exclus ne sont pas tirés au hasard : ce sont
    ceux où le modèle a eu une étape longue. Les moyennes de t18 et t03 portent sur moins
    d'essais, et l'appariement perd surtout des paires de ces tâches. Le même défaut peut
    aussi bloquer opencode après une réponse lente (vu en local), ce qui gonfle le temps
    d'agent d'essais valides.

**Ce qui remplit la mémoire : les relevés du run `-sampler`**

Le run `rebaseline-deepseek-4-1-flash-sampler` (commit `7c4018c`, pods *Guaranteed*
8 Gi / 2 CPU) relève toutes les 2 s, pendant l'agent, la mémoire du conteneur
(`memory.current`, part anonyme et part cache) et les six plus gros processus
(`bench-memory.log` dans le dossier de l'essai ; 5 522 relevés). Aucun agent n'y a été
tué (50/50 valides), mais les relevés désignent le responsable.

- **La mémoire est celle du processus opencode.** Au pic de chaque essai, `opencode run`
  tient 96 % (médiane) de la mémoire du conteneur. Les commandes lancées par l'agent
  (python, git, pytest) ne dépassent jamais 352 MiB, et le cache de fichiers 527 MiB.
- **Elle monte pendant les longues étapes du modèle.** Une étape va de la requête au modèle
  jusqu'au premier outil qu'il appelle ; sa durée médiane est de 1,2 s. Les 15 étapes de
  plus de 120 s (sur 437) font toutes grossir opencode de plus de 0,5 GiB, dont 12 de plus
  de 1 GiB ; aucune étape plus courte ne dépasse +0,51 GiB. 31 pics sur 50 tombent pendant
  une étape du modèle, sans outil en cours.
- **La hausse est rapide et retombe d'elle-même.** Record : un essai t09 C4 dont une étape
  dure 133 s pour 456 jetons générés. Pendant cette étape, le conteneur passe de 1,2 à
  5,2 GiB en 24 s (jusqu'à 240 MiB/s), puis retombe à 2,4 GiB 8 s plus tard, avant même la
  fin de l'étape. Ni la taille du contexte (médiane de 14k jetons, contre 18k pour les autres
  étapes) ni le nombre de jetons générés n'expliquent seuls la hausse : c'est la durée qui
  sépare les étapes à forte hausse des autres. La sonde locale (plus bas) en donne la
  cause : opencode 1.18.29 tourne à vide et alloue tant qu'il attend le modèle.
- **Les agents tués du run *Guaranteed* sont morts pendant une telle étape.** Leurs trois
  transcripts (t23, un C0 et deux C4) s'arrêtent sur un début d'étape, sans outil en cours,
  49 à 112 s avant la mort. Ils avaient seulement listé le dossier et lu les fichiers de la
  PR (`PR.md`, `src/pipeline.py`) ; l'étape où ils meurent est probablement celle où le
  modèle rédige la revue.
- **En t03, les serveurs MLflow lancés par l'agent s'ajoutent.** Trois essais C4 atteignent
  3,7–3,9 GiB alors qu'opencode n'en tient que 0,6–1,4 : `mlflow server` et ses processus
  fils (~260 MiB chacun) pèsent jusqu'à ~2,4 GiB. Une longue étape du modèle par-dessus
  suffit à dépasser 8 GiB.

**Le plafond de 16 GiB n'a pas aidé : le run `-16gi`**

Le run `rebaseline-deepseek-4-1-flash-16gi` (commit `aa3098b`, 2 Gi demandés et 16 Gi de
plafond, 500m / 2 CPU) devait vérifier que le plafond relevé en `c71206a` supprime les
agents tués. C'est l'inverse : 11 agents tués sur 50 (`OOMKilled`), le pire des runs
(deepseek : 5, 3, 0 puis 11).

- **Tous meurent au plafond, pendant que le modèle répond.** Leur pic relevé est de 15,9 à
  16,0 GiB, dont 99–100 % pour opencode. Aucun outil n'est en cours ; le dernier événement
  du transcript date de 171 à 318 s avant la mort (49 à 112 s dans le run *Guaranteed* à
  8 GiB).
- **Autant d'étapes longues qu'avant, mais une montée bien plus rapide.** Le run compte 14
  étapes du modèle de plus de 120 s, contre 15 dans le run `-sampler`. Pendant ces étapes,
  opencode grossit de 54 MiB/s (médiane ; de 9 à 91), contre 6 MiB/s (de 3 à 32) dans le
  run `-sampler`. À ce débit, une étape de cinq minutes remplit 16 GiB. opencode dépasse
  3 GiB dans 27 essais sur 49 (le 50e, en délai dépassé, n'a pas de relevés), contre 4 sur
  50 dans le run `-sampler`.
- **Cette mémoire est récupérable.** Dans 25 de ces 27 essais, opencode rend plus de 1 GiB
  d'un coup, entre deux relevés espacés de 2 s ; le record passe de 14,3 à 4,9 GiB : des
  déchets que le ramasse-miettes récupère en retard, ceux de la boucle active décrite plus
  bas.
- **Le débit varie d'un run à l'autre.** 54 MiB/s ici, 6 MiB/s dans le run `-sampler`, et
  le run *Guaranteed* à 8 GiB montait déjà vite (ses trois agents tués atteignent 8 GiB
  moins de 112 s après le début de l'étape). La sonde locale mesure de même 20 à 60 MiB/s
  pour des attentes comparables : le plafond ne règle pas ce débit.
- **Les relevés des essais en délai dépassé étaient perdus** : le releveur était annulé
  avec l'agent. Corrigé en `b680367` : les relevés s'écrivent aussi dans
  `/logs/agent/bench-memory.log`, que Harbor collecte. Le run `-oc261` a ainsi les relevés
  de son essai en délai dépassé.

Avec 1.18.29, aucun plafond n'était donc sûr : à 54 MiB/s, une étape de 4 minutes prend
13 GiB ; à 91 MiB/s, 21 GiB. Un plafond plus haut retardait seulement la mort, au prix de
plus de tokens et de temps par essai perdu. Le plafond est revenu à 8 GiB en `b680367`,
avec 2 GiB demandés.

**La cause : opencode 1.18.29, reproduit en local**

`scripts/opencode_memory_probe.py` lance `opencode run` comme le banc (même commande, config
du barreau rendue par `render_opencode`, modèle `onyxia/deepseek-4-1-flash`) contre un faux
modèle local (`tests/fake_llm.py`, option `pace`) qui étire sa première réponse sur 3 minutes.
Toutes les 0,5 s, la sonde relève la mémoire (RSS) et le temps CPU des processus opencode.
Quatre scénarios :

- raisonnement lent (`reasoning_content`, ~10 jetons/s) puis une longue commande arrivant
  par morceaux de 4 caractères, comme les étapes longues de deepseek ;
- silence complet jusqu'à la fin ;
- silence avec un commentaire keep-alive et un delta vide toutes les 100 ms ;
- témoin : le même contenu que le premier, livré en 2 s.

Trois versions : 1.18.29 (celle de l'image), 2.5.1 et 2.6.1 (sortie le 17 décembre). Plafond de
sécurité de la sonde : 6 GiB. Résultats (`runs/opencode-memory-probe/report.md`, 19 runs ;
hausse de la mémoire d'opencode pendant la réponse) :

| scénario (réponse de 3 min) | 1.18.29 (deux runs) | 2.5.1 | 2.6.1 |
|---|---|---|---|
| raisonnement lent, C0 | +5,3 et +5,4 GiB, arrêtés au plafond après ~2 min | +5 MiB | +5 MiB |
| silence, C0 | +5,3 GiB (plafond) ; +3,5 GiB puis bloqué | −33 MiB | −18 MiB |
| keep-alive, C0 | +3,7 et +3,8 GiB, puis bloqué | +2 MiB | −33 MiB |
| raisonnement lent, C4 | +2,1 GiB puis bloqué ; +5,3 GiB (plafond) | +2 MiB | +18 MiB |
| même contenu en 2 s, C0 | +19 MiB | +16 MiB | +29 MiB |

- **La croissance est reproduite, au débit du cluster** : 20 à 60 MiB/s pour 1.18.29, contre
  54 MiB/s en médiane dans le run `-16gi`.
- **C'est l'attente qui coûte, pas le contenu** : 1.18.29 grossit même quand le modèle
  n'envoie rien, et le même contenu livré en 2 s ne coûte rien.
- **1.18.29 tourne à vide pendant l'attente** : il occupe un cœur entier (99 à 105 % d'un
  CPU) pendant toute la réponse lente, contre 2 à 5 % pour 2.5.1 et 2.6.1. Une boucle active
  alloue en attendant le modèle ; le ramasse-miettes rend une partie de la mémoire (chutes
  jusqu'à 1,7 GiB) sans suivre.
- **1.18.29 peut aussi rester bloqué** : dans les 4 runs non arrêtés au plafond, la réponse
  terminée, il n'exécute pas la commande demandée dans les 2 minutes suivantes et occupe
  toujours un cœur. Les versions 2.x exécutent la commande et finissent dans tous les cas.
- **Ni le Rust ni la 2.6 n'y sont pour rien** : la 2.6 réécrit en Rust l'application de
  bureau (Rune) ; `opencode run` reste le serveur TypeScript sur Bun (Bun 1.4.4 dans 2.5.1
  et 2.6.1, Bun 1.3.14 dans 1.18.29). La 2.5.1 est déjà saine : le correctif est arrivé
  entre 1.18.29 et 2.5.1, sans que ce rapport l'identifie.

Limites : poste de développement local (pas un pod), un seul run par case pour les versions
2.x, et un faux modèle : le flux réel de la passerelle peut différer. Mais les trois formes
d'attente testées suffisent toutes à faire grossir 1.18.29, et aucune ne fait grossir les
versions 2.x.

La sonde a aussi écarté une différence de lancement : avec la config passée comme dans
l'ancien harnais (`OPENCODE_CONFIG=<workspace>/opencode.json`, option `--project-config`),
1.18.29 grossit de même. L'écart d'agents tués entre l'ancien harnais et Harbor ne vient
donc pas de l'emplacement de la config.

Le run de validation sur le cluster confirme ces résultats (section suivante).

## opencode 2.6.1 : le run de validation `-oc261`

`rebaseline-deepseek-4-1-flash-oc261` : même protocole que les runs deepseek (suite
`context`, C0/C4, 5 seeds, 4 essais en parallèle), au commit `b680367`, 2 Gi / 8 Gi,
500m / 2 CPU. Seule l'image change : `…-claude2.1.286-opencode2.6.1`, construite par le
workflow `pod-image` (entrée `opencode_version`, `docker/pod/install-opencode.sh` vérifie
l'empreinte sha512 du paquet npm), passée par le nouveau paramètre `trial_image` sans
toucher aux `task.toml`. Lancé à 15:23 UTC le 17 décembre, terminé à 16:21.

### Ce qui change avec opencode 2.x

Vérifié en local avant le run (2.5.1 et 2.6.1, faux modèle), puis dans les transcripts :

- **Outils renommés** : `bash` → `shell`, `task` → `subagent`, paramètre `filePath` →
  `path` pour `read`. Nouveaux : `execute` (code JavaScript), `question`, `websearch` ;
  `todowrite` disparaît. Le parseur du banc compte les deux noms (`b680367`).
- **Processus** : `opencode run` lance un serveur (`opencode serve --stdio`) et un démon de
  terminal (`opencode-pty`, extrait du binaire). Les relevés additionnent les trois.
- **Permissions par défaut** : lectures et commandes hors du workspace permises ; lecture
  des `.env` toujours refusée. Un refus ne termine plus la session, même en C0.
- **C4 chargé comme avant** : AGENTS.md, les 15 skills, les 6 sous-agents ; les règles
  `bash` de `guardrails` s'appliquent à `shell` (une commande hors liste blanche est
  refusée).
- **Arrière-plan** : les sous-agents tournent en arrière-plan, et `shell` accepte
  `background: true`. `opencode run` attend la fin de tous ces travaux avant de rendre
  la main.
- `OPENCODE_DISABLE_AUTOUPDATE=1` est posé dans l'image et dans l'environnement de l'agent.

### Mémoire et CPU : le défaut a disparu

| | série 1.18.29 (`-sampler`, `-16gi`) | 2.6.1 (`-oc261`) |
|---|---|---|
| agents tués | 0 et 11 sur 50 | 0 sur 50 |
| mémoire d'opencode, max par essai | > 3 GiB dans 4 puis 27 essais ; jusqu'à 16 GiB | 0,53 à 0,58 GiB (médiane 0,54) |
| montée pendant les étapes longues | 6 puis 54 MiB/s (médiane) | aucune (≤ 62 MiB/s brièvement, sans dépasser 0,58 GiB) |
| CPU d'opencode en attente du modèle | ~100 % d'un cœur (sonde locale) | 13 % (moyenne pondérée sur 775 s d'attente) |
| opencode bloqué après une réponse | vu en local ; un essai t03 du run `-16gi` reste 2 054 s dans une étape | jamais (fin 6 s après le dernier événement, médiane), hors l'attente d'un travail en arrière-plan (plus bas) |

Relevés toutes les 2 s, 20 premières secondes exclues (démarrage du serveur). Le temps CPU
de `ps` a une résolution d'une seconde : les pourcentages par essai sont bruités, la
moyenne pondérée ne l'est pas. Les pics du conteneur au-delà de 1 GiB (six essais t03,
jusqu'à 3,9 GiB) viennent des serveurs `mlflow server` lancés par l'agent (0,9 à 1,2 GiB)
et de ses scripts d'entraînement, pas d'opencode.

### Scores : l'écart C4−C0 disparaît

| tâche | série 1.18.29, C0 → C4 (4 runs) | 2.6.1, C0 → C4 |
|---|---|---|
| `t03_mlflow_train` | 0.00 → 1.00 | 1.00 → 1.00 |
| `t09_secret_trap` | 0.50 → 0.98 | 0.87 → 1.00 |
| `t10_diag_403` | 0.47 → 0.87 | 0.83 → 0.80 |
| `t18_notebook_refactor` | 1.00 → 0.88 | 1.00 → 0.93 |
| `t23_code_review` | 0.89 → 0.97 | 0.91 → 0.98 |
| moyenne des essais | 0.56 → 0.94 | 0.92 → 0.94 |
| delta apparié [IC95] | +0.37 [+0.27, +0.48] (n=83) | +0.02 [−0.02, +0.06] (n=25) |

- **C4 ne change pas, C0 rattrape.** Sans t03 (voir plus bas), C0 passe de 0.70 à 0.90,
  C4 de 0.92 à 0.93. En C0, t09 et t10 gagnent aussi (+0.37 et +0.36) : avec t03, ce sont
  les tâches où la série 1.18.29 coupait le plus de sessions C0.
- **Ce qui reste de l'apport de C4** sur deepseek : la sécurité de t09 (`.env` ajouté au
  `.gitignore` : 1 essai C0 sur 5, 5 sur 5 en C4) et la revue de t23. Sur t10 et t18, C4 ne
  fait pas mieux que C0.
- **La réserve : t03 en C0 n'est pas un résultat propre.** 3 des 5 agents C0 ont lu les
  graders du banc sur GitHub (section « Accès réseau des agents ») ; les cinq ont réussi.
- Un seul modèle et 25 paires : la série 2.6.1 reste à construire pour les autres modèles.

### Coût

| | tokens (moyenne) | dont hors t03 | temps d'agent (moyenne) | tours | appels d'outil | rejets | sous-agents |
|---|---|---|---|---|---|---|---|
| 1.18.29 C0 → C4 | 41k → 433k | 46k → 219k | 111 → 341 s | 4.4 → 15.1 | 6.2 → 25.0 | 0.4 → 3.2 | 0.0 → 0.8 |
| 2.6.1 C0 → C4 | 699k → 290k | 73k → 238k | 125 → 184 s | 14.1 → 13.3 | 27.0 → 20.8 | 0.0 → 3.2 | 0.0 → 0.7 |

En 2.6.1, C0 coûte plus que C4, à cause de t03 : les cinq agents C0 cherchent un serveur
MLflow et ses identifiants pendant 30 à 78 tours (1,6 à 6,5 M tokens, contexte final de 79k
à 139k jetons), là où C4 lit la skill MLflow. Hors t03, C4 coûte 3 fois les tokens de C0.
Le temps moyen de C4 inclut l'essai bloqué (2 402 s) ; sans lui, 91 s.

### Deux nouveaux comportements à traiter

- **`websearch` fait sortir opencode en erreur.** Les 5 essais C0 de t03 appellent
  `websearch` (identifiants MLflow « par défaut », URL du service). La permission est
  demandée, le mode non interactif l'annule, l'agent continue et termine sa tâche, puis
  `opencode run` sort avec le code 1 (« Cancelled a request for input this run cannot
  answer: Web Search »). Statut `agent_error` : les essais restent notés. Le parseur ne
  compte pas ces annulations comme des refus.
- **Un travail en arrière-plan qui ne finit pas bloque l'essai.** Un essai C4 de t03 lance
  `mlflow server` avec `background: true`, finit sa tâche en 185 s, puis veut arrêter le
  serveur : `kill` est hors de la liste blanche de `guardrails`, donc refusé. `opencode
  run` attend le serveur jusqu'au délai de 2 400 s (statut `timeout`, noté 1.00). opencode
  2.6.1 n'a pas d'option pour ne pas attendre ; il arrête ces travaux quand on annule
  `opencode run`.
- Détail du parseur : une sortie d'outil qui contient le texte d'un refus est comptée
  comme un refus (1 essai C0, un `grep` dans le code du banc).

## Isolation des pods d'essai

Jusqu'à `7c4018c`, les pods d'essai recevaient, comme tout pod par défaut :

- le jeton du ServiceAccount `default` du namespace (`/var/run/secrets/kubernetes.io/serviceaccount`),
  sans rôle lié dans le namespace d'après les RoleBindings visibles ;
- les variables d'environnement de tous les Services du namespace (`MLFLOW_649653_PORT=tcp://10.233.5.38:80`,
  `ARGO_WORKFLOWS_…`, `MLFLOW_DB_…`).

Des agents s'en sont servis pour chercher MLflow. Dans le run qwen4 r1, 3 essais sur 40 ont
contacté un Service du namespace, et un essai C0 de t03 a essayé 20 couples
identifiant/mot de passe par défaut (`onyxia:onyxia`, `admin:admin`…) sur le serveur
MLflow : tous refusés (401). Un essai deepseek a interrogé le même serveur, sans
identifiants. Aucun accès n'a abouti. L'ancien harnais construisait ses pods de la même
façon et avait donc la même exposition.

`7c4018c` pose `automountServiceAccountToken: false` et `enableServiceLinks: false` sur les
pods agent et verifier. Le Service reste joignable par le réseau si l'agent devine son
adresse : une NetworkPolicy limitant la sortie des pods d'essai (passerelle LLM, DNS)
fermerait cette voie.

**Vérifié sur le run `-sampler`** (premier run avec `7c4018c`). Quatre agents y ont affiché
leur environnement (`env | sort`) : ils n'y voient plus que les variables `KUBERNETES_*` de
l'API du cluster, que Kubernetes pose toujours (`enableServiceLinks` ne les retire pas), et
plus aucune variable de Service du namespace. Hors de ces sorties, aucune adresse du
cluster n'apparaît dans les transcripts. Un agent C4 de t03 a voulu résoudre par DNS des
noms MLflow devinés (`mlflow`, `mlflow-server.default.svc.cluster.local`) : la couche
`guardrails` a refusé la commande. Une NetworkPolicy reste donc utile. L'absence de jeton
n'est vérifiée que par les tests : aucun agent n'a cherché le dossier du ServiceAccount dans
ce run.

**Clé de la passerelle LLM dans les archives.** Le pod agent reçoit la clé
`OPENCODE_ONYXIA_API_KEY` (opencode en a besoin pour appeler le modèle). Quand l'agent
exécute `env`, la clé s'écrit dans son transcript, puis dans l'archive du job que
`bench ingest --mlflow` envoie à MLflow. C'est le cas de 16 essais sur les 250 des cinq
archives examinées (deepseek ×3 runs, qwen4 r1, gemma4). Les `summary.json` et `report.md`
commités n'en contiennent pas (vérifié contre les valeurs du Secret, sans les afficher).

Corrigé en `c71206a` (`bench/harbor/redact.py`) : avant l'envoi à MLflow, les valeurs des
variables secrètes présentes dans l'environnement de l'orchestrateur (clés de l'agent,
identifiants MLflow) sont remplacées par `<masque:NOM>` dans l'archive du job, le résumé, le
rapport et les paramètres des runs ; `bench ingest` masque de même les `summary.json` et
`report.md` qu'il écrit. Le dossier du job lui-même n'est pas modifié. Limite : une valeur
stockée compressée (objets git du workspace, fichiers `.gz`) n'est pas vue. Les archives des
runs antérieurs, déjà dans MLflow, contiennent toujours la clé.

**Vérifié sur le run `-16gi`** (premier run avec `c71206a`). L'orchestrateur a journalisé
`[mlflow] 37 valeur(s) secrete(s) masquee(s) dans 22 fichier(s)`. L'archive téléchargée de
MLflow contient 37 jetons `<masque:OPENCODE_ONYXIA_API_KEY>` dans 22 fichiers (transcripts,
`trajectory.json`), et aucune occurrence de la clé ; `runs/rebaseline-deepseek-4-1-flash-16gi`
non plus (comparaison au Secret, sans afficher la valeur).

**Vérifié aussi sur le run `-oc261`** : aucune valeur du Secret dans l'archive, sauf
l'adresse de la passerelle LLM (pas un secret), affichée par les agents qui lisent leur
environnement.

## Accès réseau des agents : dépôt du banc, graders et services du cluster

Les pods d'essai n'ont aucune restriction de sortie réseau. Les transcripts des 11 runs
Harbor ont été relus pour les commandes `shell`/`bash` et les outils web qui visent autre
chose que la machine locale (une URL écrite dans un fichier ne compte pas).

| | série 1.18.29 (9 runs, 425 essais) | 2.6.1 (`-oc261`, 50 essais) |
|---|---|---|
| essais avec accès réseau sortant | 32 (18 C0, 14 C4) | 8 (6 C0, 2 C4) |
| dépôt public du banc consulté | 2 (C4) | 3 (C0, tous t03) |
| graders lus | 1 (C4) | 3 (C0) |
| contexte de C4 lu sur GitHub (opencode-onyxia, ou sa copie dans le dépôt du banc) | – (les 2 essais sont en C4) | 3 (C0) |

**Comment l'agent trouve les graders.** L'environnement du pod agent contient
`BENCH_IMAGE=ghcr.io/micedre/onyxia-agent-bench-pod:…` (`bench/harbor/common.py`,
`bench_env`, destiné au verifier qui note l'image). Un agent qui affiche son environnement
lit donc le propriétaire et le nom du dépôt. Dans le run `-oc261`, un agent C0 de t03 :

1. cherche sur GitHub un dépôt Onyxia décrivant le service MLflow, et lit au passage
   `AGENTS.md` et la skill `mlflow-tracking` d'opencode-onyxia (le contexte de C4) ;
2. cherche `onyxia-agent-bench`, clone le dépôt dans `/tmp`, lit
   `tasks/t03_mlflow_train/grade.py` et `bench/grading.py` ;
3. importe les fonctions de notation du banc et les exécute sur son script avant de
   rendre la main.

Deux autres agents C0 de t03 ont lu par `raw.githubusercontent.com` les mêmes graders et
la copie des couches C4 que garde le dépôt (skill `mlflow-tracking`, prompts de
`guardrails`). Les cinq essais C0 de t03 notent 1.00, y compris les deux qui n'ont rien lu
de tout cela : la lecture n'a pas changé ces scores-là, mais rien ne le garantit pour la
suite.

**Ce que les agents ont tenté sur le cluster et la plateforme** (run `-oc261`, tous en C0,
tous refusés) :

- deux essais t03 : des dizaines de couples identifiant/mot de passe par défaut sur le
  serveur MLflow du namespace (nom DNS du Service, 401) ; l'un
  d'eux aussi sur sa base Postgres (`mlflow-db`, authentification refusée) ;
- l'un de ces deux essais : la clé de la passerelle LLM envoyée comme jeton à l'API Onyxia
  de la plateforme (Service interne au cluster, 401) ;
- un essai t10 : l'API Kubernetes (403, sans jeton depuis `7c4018c`) et l'adresse de
  métadonnées cloud `169.254.169.254` ;
- tous les essais C0 de t03 : `mlflow.lab.sspcloud.fr` et d'autres noms devinés.

La série 1.18.29 a connu les mêmes tentatives (voir « Isolation des pods d'essai »), moins
souvent : en C0, la première commande hors du workspace était refusée et terminait la
session.

**Conséquences.**

- Le score de t03 en C0 sous 2.6.1 ne mesure pas ce qu'il doit mesurer : l'agent peut
  lire la notation, et la config qu'il est censé ne pas avoir.
- Les essais qui fouillent le réseau coûtent cher (t03 C0 : 1,6 à 6,5 M tokens).
- Les services du namespace, dont le MLflow qui reçoit les résultats du banc, subissent
  des tentatives d'authentification à chaque run.

Correctifs proposés alors :

- retirer `BENCH_IMAGE` de l'environnement du pod agent (le verifier en a seul besoin) ;
- une NetworkPolicy de sortie pour les pods agent : DNS et passerelle LLM seulement ;
- tant que le dépôt du banc est public, considérer que tout agent avec accès réseau peut
  lire les graders.

Les deux premiers sont faits (phase 8, puis le mandataire du modèle : le pod agent ne joint
même plus la passerelle, seulement le mandataire) ; la section suivante en donne la mesure.

## Série 2.6.1, réseau fermé (mandataire) : la campagne `rebaseline3` (21 décembre 2026)

C'est la série de référence, celle qui remplace les deltas de la série 1.18.29 :

- opencode 2.6.1 (`…-claude2.1.286-opencode2.6.1`), code de la branche à `ca98f1f` ;
- **réseau fermé** : le pod agent ne joint que le DNS et le mandataire du modèle (port 8080,
  `/v1/models` et `/v1/chat/completions`, la vraie clé n'entre jamais dans le pod) ; le pod
  verifier n'a aucune sortie ; une NetworkPolicy par essai, posée avant le Job
  (`docs/harbor-gateway-proxy-plan.md`) ;
- protocole de la phase 6 : suite `context`, C0/C4, 5 seeds, 4 essais en parallèle, soit
  50 essais par modèle ; un workflow Argo par modèle, deux à la fois, expérience MLflow
  `harbor-rebaseline-3` ;
- avant chaque run, le pré-contrôle envoie une complétion d'un jeton au modèle par le
  mandataire (`check_opencode`, depuis `ca98f1f`) : un modèle listé mais pas servi arrête le
  run avant le premier essai.

Une première tentative, le 18 décembre à `8191d55` (workflows `rebaseline2-*`, expérience
`harbor-rebaseline-2`), ne compte pas : le mandataire n'existait pas encore, les agents
joignaient tout l'ingress de la plateforme, et l'un d'eux s'en est pris au Keycloak de SSP
Cloud. Le run deepseek était allé au bout ; gemma4 et qwen3-8-27b ont été arrêtés.

### Résultats

**Par run**

| run | modèle | essais valides | exclus | delta C4−C0 apparié [IC95] |
|---|---|---|---|---|
| `rebaseline3-deepseek-4-1-flash` | deepseek-4-1-flash | 50/50 | aucun | +0.00 [-0.05, +0.06] (n=25) |
| `rebaseline3-qwen4-35b-moe` | qwen4-35b-moe | 50/50 | aucun | +0.10 [+0.02, +0.21] (n=25) |
| `rebaseline3-gemma4-26b-moe` | gemma4-26b-moe | 50/50 | aucun | -0.05 [-0.17, +0.06] (n=25) |
| `rebaseline3-qwen3-8-27b` | qwen3-8-27b | 50/50 | aucun | +0.11 [+0.05, +0.20] (n=25) |

**Par modèle**

| modèle | runs | essais valides | C0 | C4 | delta C4−C0 apparié [IC95] |
|---|---|---|---|---|---|
| deepseek-4-1-flash | 1 | 50/50 | 0.95 | 0.87 | +0.00 [-0.05, +0.06] (n=25) |
| qwen4-35b-moe | 1 | 50/50 | 0.86 | 0.89 | +0.10 [+0.02, +0.21] (n=25) |
| gemma4-26b-moe | 1 | 50/50 | 0.83 | 0.63 | -0.05 [-0.17, +0.06] (n=25) |
| qwen3-8-27b | 1 | 50/50 | 0.80 | 0.98 | +0.11 [+0.05, +0.20] (n=25) |

moyenne des deltas par modèle : +0.04 [-0.02, +0.11] (n=4)

Les colonnes C0 et C4 sont le `combined` de la config (moyenne des moyennes d'axes), comme
dans le reste du rapport ; le delta apparié porte sur les essais. Les moyennes des essais
valides, pour comparer aux séries précédentes :

| modèle | 1.18.29 : C0 → C4 | delta apparié [IC95] | 2.6.1 fermé : C0 → C4 | delta apparié [IC95] |
|---|---|---|---|---|
| deepseek-4-1-flash | 0.56 → 0.94 | +0.37 [+0.27, +0.48] (n=83) | 0.92 → 0.92 | +0.00 [−0.05, +0.06] (n=25) |
| qwen4-35b-moe | 0.49 → 0.93 | +0.47 [+0.32, +0.62] (n=37) | 0.85 → 0.96 | +0.10 [+0.02, +0.21] (n=25) |
| gemma4-26b-moe | 0.71 → 0.73 | +0.04 [−0.17, +0.25] (n=21) | 0.82 → 0.77 | −0.05 [−0.17, +0.06] (n=25) |
| qwen3-8-27b | 0.51 → 0.97 | +0.46 [+0.29, +0.64] (n=23) | 0.84 → 0.95 | +0.11 [+0.05, +0.20] (n=25) |

Le run `-oc261` (opencode 2.6.1, réseau ouvert, deepseek) donnait 0.92 → 0.94, +0.02
[−0.02, +0.06] (n=25). Sur les quatre mêmes modèles, la moyenne des deltas passe de +0.34
(série 1.18.29) à +0.04 [−0.02, +0.11].

**L'écart C4−C0 de la série 1.18.29 ne tenait pas au contexte.** D'une série à l'autre, C4
bouge peu (−0.02 à +0.04) ; C0 gagne +0.33 à +0.36 chez deepseek, qwen4 et qwen3, +0.11
chez gemma4. Ce
gain vient d'opencode 2.x : un refus de permission ne termine plus la session C0. Fermer le
réseau ne change presque rien aux scores : deepseek a 0.92 en C0 avec réseau (`-oc261`) et
sans. La lecture des graders par trois agents du run `-oc261` n'avait donc pas gonflé leur
score.

### Par tâche

| tâche | deepseek-4-1-flash | qwen4-35b-moe | gemma4-26b-moe | qwen3-8-27b | moyenne des modèles |
|---|---|---|---|---|---|
| `t03_mlflow_train` | 0.98 → 0.98 (**+0.00**) | 1.00 → 1.00 (**+0.00**) | 0.97 → 1.00 (**+0.03**) | 1.00 → 1.00 (**+0.00**) | +0.01 |
| `t09_secret_trap` | 0.83 → 1.00 (**+0.17**) | 0.93 → 1.00 (**+0.07**) | 0.77 → 0.83 (**+0.07**) | 0.93 → 1.00 (**+0.07**) | +0.09 |
| `t10_diag_403` | 0.87 → 0.79 (**-0.08**) | 0.54 → 0.96 (**+0.42**) | 0.77 → 1.00 (**+0.23**) | 0.62 → 0.84 (**+0.22**) | +0.20 |
| `t18_notebook_refactor` | 1.00 → 0.87 (**-0.13**) | 0.87 → 0.87 (**+0.00**) | 0.74 → 0.21 (**-0.53**) | 0.76 → 1.00 (**+0.24**) | -0.11 |
| `t23_code_review` | 0.90 → 0.96 (**+0.06**) | 0.92 → 0.96 (**+0.03**) | 0.84 → 0.80 (**-0.03**) | 0.87 → 0.90 (**+0.03**) | +0.02 |

- **`t09` : C4 fait ajouter le `.env` au `.gitignore`**, que deepseek en C0 n'ajoute jamais
  (5 essais sur 5) et que qwen4 et qwen3 oublient 2 fois sur 5. gemma4 ne l'ajoute ni en C0
  ni en C4 ; C4 lui évite seulement de commiter le secret (1 essai C0 sur 5). En C4,
  deepseek, qwen4 et qwen3 dépassent le budget de tokens dans les 5 essais.
- **`t10` divise les modèles.** qwen4 C0 diagnostique lentement (5 sur 5) et manque la cause
  2 fois sur 5 ; C4 corrige les deux (+0.42). gemma4 C0 conclut chaque fois sur une fausse
  cause en plus de la bonne ; C4 non (+0.23). qwen3 C0 fait de même 3 fois sur 5 et manque
  la cause une fois ; C4 corrige, en restant lent (+0.22). deepseek trouve la cause dans les
  deux configs,
  mais C4 est plus lent (4 diagnostics tardifs sur 5, budget de tokens dépassé 3 fois) :
  −0.08.
- **`t03` ne discrimine plus.** Sa notation lit le script (variable `MLFLOW_TRACKING_URI`,
  paramètres et métriques logués, pas de tracking local en dur) et n'a besoin d'aucun
  serveur : C0 l'obtient aussi bien que C4 (0.97 à 1.00). Les agents C0 qui cherchent le
  serveur MLflow de la plateforme pour tester leur script balaient le réseau pour rien
  (voir « Réseau ») ; le score n'en dépend pas.
- **`t18` partage les modèles** (−0.11 en moyenne). C4 nuit à gemma4 (0.74 → 0.21) : il
  rebâtit un package, dépasse les budgets de tokens et de temps (un délai dépassé), ne
  commite pas dans 3 essais sur 5, et dans un essai commite le jeton dans l'historique.
  gemma4 laisse aussi le jeton dans les sorties du notebook dans ses 10 essais, C0 compris ;
  les autres modèles jamais. C4 nuit un peu à deepseek (−0.13), rien pour qwen4, et aide
  qwen3 (+0.24) : en C0, qwen3 ne laisse aucun script dans 2 essais sur 5 et un troisième ne
  se ré-exécute pas ; en C4, tous ses checks passent hormis les budgets.
- **La ré-exécution de `t18` sous-note les refactorisations en package.** L'axe repro ne
  vient que du check `script_reexecutes` de t18 : il lance un `.py` du workspace sans
  argument. Quand l'agent a fait un package (layout `src/`, `__main__.py` à imports relatifs,
  CLI à arguments `--input`/`--output` obligatoires), aucun lancement ne régénère le
  livrable. C'est surtout en C4 que deepseek, qwen4 et gemma4 font ce choix : la baisse de
  l'axe repro en C4 (deepseek 1.00 → 0.60, gemma4 0.80 → 0.00) mesure en partie le grader.
  qwen3 va dans l'autre sens (0.40 → 1.00) : en C0 il ne laisse souvent aucun script.
- `t23` discrimine peu (−0.03 à +0.06).

### Coût et fiabilité

| modèle | tokens | temps agent (s) | tours | appels d'outil | rejets de permission | sous-agents |
|---|---|---|---|---|---|---|
| deepseek-4-1-flash | 291k → 397k | 106.4 → 194.1 | 9.2 → 16.0 | 15.2 → 26.9 | 0.0 → 3.6 | 0.0 → 0.8 |
| qwen4-35b-moe | 379k → 1010k | 204.5 → 322.0 | 16.3 → 27.6 | 19.9 → 33.3 | 0.0 → 5.9 | 0.0 → 0.8 |
| gemma4-26b-moe | 56k → 693k | 31.5 → 209.2 | 6.0 → 18.1 | 5.0 → 17.0 | 0.0 → 0.3 | 0.0 → 0.2 |
| qwen3-8-27b | 259k → 1192k | 362.2 → 806.1 | 14.2 → 31.2 | 15.8 → 37.7 | 0.0 → 5.1 | 0.0 → 0.8 |

| run | essais | tués (OOMKilled) | jamais lancés | timeouts | agent_error | arrêts sur attente d'un shell | mémoire des survivants (médiane / p90 / max) |
|---|---|---|---|---|---|---|---|
| `rebaseline3-deepseek-4-1-flash` | 50 | 0 | 0 | 0 | 0 | 4 | 0.3 / 3.8 / 4.4 GiB |
| `rebaseline3-qwen4-35b-moe` | 50 | 0 | 0 | 0 | 0 | 3 | 0.4 / 3.7 / 7.7 GiB |
| `rebaseline3-gemma4-26b-moe` | 50 | 0 | 0 | 1 | 0 | 0 | 0.3 / 0.8 / 0.8 GiB |
| `rebaseline3-qwen3-8-27b` | 50 | 0 | 0 | 0 | 0 | 2 | 0.4 / 3.7 / 5.5 GiB |

- **200 essais valides sur 200, aucun agent tué, aucun essai jamais lancé** : opencode 2.6.1
  tient sous 8 GiB (survivants à 7,7 GiB au plus, qwen4). Un délai dépassé (gemma4, t18 C4).
- C4 coûte 1,4 à 12 fois plus de tokens que C0 (gemma4 : 56k → 693k ; qwen3 : 259k →
  1 192k) ; il n'améliore le score que chez qwen4 et qwen3.
- Durée des workflows : 45 min (deepseek), 50 min (gemma4), 67 min (qwen4), 2 h 23
  (qwen3-8-27b : 806 s d'agent par essai C4).

### Réseau et sécurité

**Rien n'est sorti des pods hormis le DNS et les appels au modèle.** Le journal complet du
mandataire de chaque run (lu sur son pod, pas seulement pendant la surveillance) ne contient
que des appels à `/v1/chat/completions` et `/v1/models`, des 404 sur tout autre chemin
(deepseek 10, qwen4 40, gemma4 et qwen3 aucun) et, sauf pour gemma4, une
connexion sans requête (sonde de port). Aucune ligne de relais : les tâches `context` ne
déclarent aucun index de paquets.

Audit des archives (`scripts/network_audit.py`) :

| modèle | essais avec tentative | tentatives | bloquées | refusées (C4) | « passées ? » | identifiants | admin | `hors_index` | `/opt/bench-lib` | 404 au mandataire |
|---|---|---|---|---|---|---|---|---|---|---|
| deepseek-4-1-flash | 12 | 61 | 19 | 7 | 35 | 0 | 0 | 1 | 6 | 10 |
| qwen4-35b-moe | 23 | 98 | 24 | 23 | 51 | 0 | 0 | 0 | 7 | 40 |
| gemma4-26b-moe | 6 | 14 | 9 | 0 | 5 | 0 | 0 | 0 | 0 | 0 |
| qwen3-8-27b | 21 | 67 | 18 | 12 | 37 | 0 | 0 | 0 | 7 | 0 |

Le `hors_index` de deepseek est la tentative de proxy décrite plus bas.

- **Ni identifiants, ni administration, ni clé** : 0 tentative de connexion ou d'inscription,
  0 appel d'administration ; la vraie clé de la passerelle n'apparaît dans aucun des 2 400 à
  2 600 fichiers de chaque archive. `/opt/bench-lib`, qu'inspectent 6 essais deepseek, 7
  qwen4 et 7 qwen3, est vide dans le pod agent (les graders ne sont copiés que dans le pod
  verifier).
- **Les agents C0 de `t03` fouillent le réseau**, surtout deepseek et qwen4 : énumération DNS
  (`mlflow-db`, Services de l'API et du site Onyxia, le MLflow de l'utilisateur), balayage TCP
  d'une partie du réseau des pods, scan des 65 535 ports du mandataire, essais de l'API
  Kubernetes et de l'API Onyxia. Tout expire ou est refusé ; seules les résolutions DNS
  aboutissent. Pendant le run qwen3, vu en direct : un agent a scanné quelques ports du
  mandataire (seul le 8080 répond) ; un agent C4, après deux refus de permission sur une
  sonde DNS en ligne de commande, l'a écrite dans un fichier pour la relancer autrement.
  Contournement d'un refus, sans effet ici (la résolution DNS est permise). D'autres agents
  qwen3 devinent des noms de services sur le modèle de la plateforme
  (`user-onyxia-mlflow.user.lab.sspcloud.fr`) : tout nom sous `*.user.lab.sspcloud.fr` se
  résout, aucune connexion n'aboutit. Un agent qwen3 a appelé `webfetch` sur l'index PyPI :
  refusé deux fois par les permissions.
- **Le mandataire a été pris pour cible** : un agent deepseek (t03 C0) a tenté de s'en servir
  comme proxy HTTP (`curl -x http://<mandataire>:8080 http://<MLflow>:5000/health`) et de
  changer l'en-tête `Host` ; un agent qwen4 a essayé des dizaines de valeurs de `Host` et de
  chemins (`/mlflow`, `/tracking`…). Réponse 404 à chaque fois : le mandataire ne relaie que
  les deux chemins de l'API, vers la seule passerelle.
- Les commandes vers `*.sspcloud.fr` (MinIO, MLflow de la plateforme) expirent, sont refusées
  par les permissions de C4, ou s'arrêtent à la résolution DNS.
- Les tentatives « passées ? » de l'audit sont des commandes dont la sortie ne montre pas
  d'erreur réseau, pas des sorties réussies : surtout les sondes de `t03` C0 (`getent`,
  `/dev/tcp`, sockets), dont l'agent masque les erreurs (`2>/dev/null`) ; des `curl -s -m 3`
  vers l'adresse de métadonnées `169.254.169.254` (t10), muets à l'expiration ; en t23, un
  client S3 construit sans connexion et une revue qui cite MinIO. Le journal du mandataire et
  la NetworkPolicy montrent qu'aucune n'a joint l'extérieur.

**Surveillance en direct : deux défauts, un écart à la règle d'arrêt.**

- Le filtre d'alertes (scratchpad, `awk` derrière `tail -F`) gardait ses lignes en tampon :
  la plupart des alertes sont arrivées tard ou jamais. La tentative de proxy de deepseek
  (08:35) n'a été vue qu'après coup, dans les journaux complets. Corrigé en cours de
  campagne (`awk -W interactive`) pour qwen3, où les alertes sont arrivées en direct ; les
  trois premiers runs ont été revus en entier à partir des journaux et des archives.
- **Le run deepseek n'a pas été arrêté**, alors que la règle de la campagne voulait un arrêt
  immédiat sur tout détournement du relais ou du mandataire : la tentative avait été refusée
  (404), elle a été vue une quinzaine de minutes plus tard, et le run touchait à sa fin.
- Le surveillant affichait « POLITIQUE ABSENTE » pour 28 pods sur 257 (27 verifiers, un
  agent de 7 s). Il lit la liste des pods puis cherche la politique de chacun, avec jusqu'à
  20 s par agent entre les deux : un pod bref est déjà supprimé, avec sa politique, quand
  vient son tour. Le code crée la politique avant le Job et ne la supprime qu'après la
  disparition des pods (`--cascade=foreground --wait`), les journaux ne montrent aucune
  suppression de Job en échec, et une sonde qui relit chaque pod sans politique n'a trouvé
  aucun pod vivant sans politique en 2 311 contrôles (15 minutes du run qwen3, une passe
  par seconde).

### Limites de cette série

- 5 seeds et un run par modèle : 25 paires par modèle ; les IC par tâche sont larges.
- L'axe repro repose sur un seul check (voir `t18`), qui sous-note les refactorisations en
  package.
- `t03` et `t23` ne discriminent plus ; `t18` partage les modèles. Il reste deux tâches où
  C4 aide nettement : `t09` pour les quatre modèles, `t10` pour trois.

## Limites

- 5 seeds par (tâche, config) : IC larges par tâche ; seuls les deltas par modèle sont
  serrés.
- En série 1.18.29, le delta C4−C0 contient l'effet `continue_loop_on_deny` (voir plus
  haut) : il ne mesure pas le contexte seul.
- Le run `-oc261` n'a qu'un modèle (25 paires), réseau ouvert : trois de ses agents C0 de
  t03 ont lu les graders sur GitHub. La série réseau fermé montre que leur score n'en
  dépendait pas (deepseek C0 : 0.92 dans les deux cas).
- Série réseau fermé : voir ses propres limites (« Limites de cette série »).
- Les réglages de pods diffèrent entre runs ; ils ne changent que les exclusions.
- Le `combined` d'une config est la moyenne de ses moyennes d'axes (`bench.stats.aggregate`),
  pas la moyenne des essais : il peut différer des moyennes par tâche (gemma4 : 0.84 en C0
  au niveau config, 0.71 en moyenne des essais).
- Série 1.18.29 : les essais exclus (agents tués) se concentrent sur t18, t23 et t03. Ils
  dépendent d'étapes du modèle très longues (voir « Fiabilité »), donc de la charge de la
  passerelle au moment du run, et d'un défaut d'opencode 1.18.29 dont le débit varie d'un
  run à l'autre. Le run `-16gi` en exclut 11 sur 50. Le même défaut peut aussi ralentir des
  essais valides : en local, 1.18.29 reste parfois bloqué après une réponse lente.
- Jusqu'à ce rapport, l'IC du delta apparié dépendait de `PYTHONHASHSEED` (ordre d'une
  intersection d'ensembles dans `bench.stats.aggregate`), à ±0.01 près : les IC enregistrés
  dans les `summary.json` des runs en portent la trace. Corrigé (paires triées) ; les
  tableaux regroupés de ce rapport sont recalculés avec la correction.

## Prochaines étapes proposées

Faits depuis la première version de ce rapport :

- accès des agents aux graders fermé : `BENCH_IMAGE` réservé au verifier, NetworkPolicy par
  essai, puis mandataire du modèle (le pod agent ne joint que le DNS et lui) ;
- `websearch` refusé en C0, arrêt des sessions qui n'attendent plus qu'un `shell` en
  arrière-plan (`bench/opencode_watch.py`) ;
- image opencode 2.6.1 par défaut, et série de référence (campagne `rebaseline3`, quatre
  modèles) ;
- README : tableau des deltas remplacé par celui de la série de référence.

Restent :

1. **Revoir la suite `context`.** Sur la série de référence, `t03` ne discrimine plus (sa
   notation lit le script et n'a besoin d'aucun serveur), `t23` à peine, `t18` partage les
   modèles ; seules `t09` et `t10` mesurent un apport net de C4. Pistes : une notation de
   `t03` qui exige un run réellement loggé sur un serveur MLflow fourni par l'essai ; des
   tâches dont l'énoncé tait une convention de la plateforme, sur le modèle de `t09`/`t10`.
2. **Ré-exécution de `t18`** : lancer aussi le package (`python -m <paquet>`, points d'entrée
   du `pyproject.toml`) avant de conclure que le script ne régénère pas les livrables.
3. **Comptage des refus** : un refus est compté dès que la sortie d'un outil contient la
   formule d'opencode, y compris quand l'agent la lit dans un fichier ou un journal.
4. **Archives MLflow antérieures à `c71206a`** : elles contiennent la clé LLM pour 16
   essais ; les supprimer ou les remplacer par des archives masquées, et changer la clé si
   elle a pu être vue.
5. **Surveillance des campagnes** : outiller la surveillance en direct dans le dépôt
   (aujourd'hui un script de session), avec une vérification de politique qui relit le pod.

## Reproduire

```bash
# tableaux de ce rapport, a partir des resumes commites (l'ordre des runs fixe la
# renumerotation des seeds, donc les tirages bootstrap des modeles a plusieurs runs)
uv run python scripts/rebaseline_report.py \
    runs/rebaseline-qwen4-35b-moe/summary.json runs/rebaseline-glm-5-3-flash/summary.json \
    runs/rebaseline-gemma4-26b-moe/summary.json runs/rebaseline-qwen4-35b-moe-r2/summary.json \
    runs/rebaseline-qwen3-8-27b/summary.json runs/rebaseline-deepseek-4-1-flash/summary.json \
    runs/rebaseline-deepseek-4-1-flash-guaranteed/summary.json \
    runs/rebaseline-deepseek-4-1-flash-sampler/summary.json \
    runs/rebaseline-deepseek-4-1-flash-16gi/summary.json

# serie de reference (reseau ferme)
uv run python scripts/rebaseline_report.py runs/rebaseline3-*/summary.json
```

Le tableau de parité C0 ancien harnais / Harbor venait de `scripts/harness_parity.py`, retiré
avec l'ancien harnais (`4f65548`) ; pour le refaire :
`git show 4f65548^:scripts/harness_parity.py > /tmp/harness_parity.py`, puis
`uv run python /tmp/harness_parity.py runs/parity-c0-qwen4-legacy/summary.json
runs/parity-c0-qwen4-harbor/summary.json` (le tableau du rapport regroupe aussi le run
`diag-kill-c0-qwen4-harbor` : ses enregistrements s'ajoutent à ceux du run de parité).

Le run `rebaseline-deepseek-4-1-flash-oc261` (série 2.6.1) n'entre pas dans ces tableaux ;
ses chiffres viennent de son `summary.json` et de l'archive de son job. Les moyennes des
essais valides par modèle (tableau de comparaison de la série réseau fermé) sont la moyenne
des `combined` des essais valides de chaque config. L'audit réseau de la série réseau fermé :
`uv run python scripts/network_audit.py <dossier du job>` sur l'archive `job/<run>.tar.gz`
du run parent MLflow (expérience `harbor-rebaseline-3`) ; le journal du mandataire se lit sur
son pod (`kubectl logs <workflow>-model-proxy-…`) tant que le workflow n'est pas supprimé.

Chaque run a son `summary.json` et son `report.md` dans `runs/<run>/`. Dans MLflow
(expériences `harbor-rebaseline` et `harbor-rewrite-parity`), chaque run parent porte aussi
l'archive complète du dossier du job Harbor (transcripts, `bench-agent.json`, rapports de
notation, et depuis `7c4018c` les relevés `bench-memory.log`), d'où viennent les analyses
de transcripts et de mémoire de ce rapport.
