# Re-baseline C0/C4 sur Harbor : rapport (16–17 décembre 2026)

Branche `feat/harbor-rewrite`. Ce rapport rassemble tout ce qui a été mesuré avec le nouveau
harnais Harbor (phase 6 de `docs/harbor-rewrite-plan.md`) : la parité avec l'ancien harnais,
les re-baselines C0/C4 de cinq modèles, la fiabilité des pods et un problème d'isolation.
Les chiffres viennent des `runs/<run>/summary.json` (écrits par `bench ingest`) et sont
recalculés par `scripts/rebaseline_report.py` (voir « Reproduire »).

## En bref

1. **Le harnais Harbor est validé.** Sur C0 (sans couches), ses moyennes par tâche
   rejoignent celles de l'ancien harnais dans les intervalles de confiance, pour un coût
   comparable.
2. **C4 bat C0 sur quatre modèles sur cinq** (delta apparié C4−C0, IC95) : qwen4-35b-moe
   +0.47 [+0.32, +0.62], qwen3-8-27b +0.46, glm-5-3-flash +0.43, deepseek-4-1-flash +0.37
   (quatre runs). gemma4-26b-moe ne gagne rien (+0.04 [−0.17, +0.25]).
3. **Une grande partie de ce gain ne vient pas du contexte.** Seule la couche `guardrails`
   (donc C4) active `experimental.continue_loop_on_deny`. Sans ce réglage, `opencode run`
   refuse d'office toute demande de permission et **la session s'arrête au premier refus**.
   34 % des essais C0 valides (70/205) s'arrêtent ainsi et notent ~0, contre 0.78–0.86 pour
   les essais C0 non coupés. L'ancien harnais avait le même biais (11 essais C0 coupés sur 25
   dans le run de parité) : les deltas du README le contiennent aussi.
4. **Le même réglage nuit à gemma4** : il répète une commande refusée des centaines de fois
   (537 et 645 fois sur deux essais t18) jusqu'au délai, d'où 3,2 M tokens par essai C4.
5. **Des pods agents meurent `OOMKilled`** (0 à 22 % des essais selon le run), à 4, 8 ou
   16 GiB, en QoS *Guaranteed* comme *Burstable* : ce n'est pas la mémoire du nœud, c'est
   le conteneur qui dépasse sa limite. Les relevés mémoire désignent **opencode lui-même** :
   son processus tient 96 à 99 % de la mémoire du conteneur au pic, et grossit pendant les
   étapes où le modèle met plusieurs minutes à répondre. **Relever le plafond à 16 GiB
   (`c71206a`) n'a pas aidé** : 11 agents tués sur 50, tous à 16 GiB. **La cause est un
   défaut d'opencode 1.18.29**, la version de l'image : reproduit en local avec un faux
   modèle lent, 1.18.29 occupe un cœur entier et grossit de 20 à 60 MiB/s tant que le modèle
   n'a pas fini de répondre, même s'il n'envoie rien. opencode 2.5.1 et 2.6.1 restent
   stables (±35 MiB) dans les mêmes conditions.
6. **Les pods d'essai n'étaient pas isolés du namespace** : jeton du ServiceAccount monté et
   variables des Services exposées. Un agent C0 a trouvé le serveur MLflow du namespace et y
   a essayé 20 couples identifiant/mot de passe par défaut (tous refusés, 401). Corrigé en
   `7c4018c` et vérifié sur un run ; une NetworkPolicy reste à poser. Autre fuite : quand
   l'agent affiche son environnement, la clé de la passerelle LLM entre dans son transcript,
   donc dans l'archive du job stockée dans MLflow (16 essais sur 250 examinés). Masquée
   avant l'envoi depuis `c71206a`.

## Protocole

| élément | valeur |
|---|---|
| tâches | suite `context` : t03, t09, t10, t18, t23 |
| configs | C0 (agent nu) et C4 (agents_md + skills + commands + guardrails), `configs/ladder.yaml` |
| seeds | 5 par (tâche, config), soit 50 essais par run |
| agent | opencode 1.18.29, `opencode run --agent build --format json`, sans `--dangerously-skip-permissions` |
| couches | rendues dans le dossier de config global de l'agent (`XDG_CONFIG_HOME`), jamais dans le workspace |
| harnais | Harbor 0.28.0 ; un pod agent puis un pod verifier séparé (sans Secret) qui note le workspace collecté |
| image | `ghcr.io/micedre/onyxia-agent-bench-pod:r4.6.1-py3.13.15-2026.09.07-claude2.1.286` |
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

**Agents tués par tâche** (tous runs)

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
- **Agents tués (responsable trouvé, pas corrigé).** Tous les agents tués ont
  `reason=OOMKilled exitCode=137` côté Kubernetes, 44 à 327 s après le début de l'agent
  (34 essais). Ils se concentrent sur t18, t23 et t03 ; un seul sur t10.
  - Ni passer de 4 à 8 GiB ni passer à 16 GiB ne les a fait disparaître. À 8 GiB, les
    essais survivants restent en général loin du plafond (médiane 1,4–2,0 GiB, p90
    2,4–3,9 GiB, page cache compris), mais la queue est longue : en C4, des survivants
    atteignent 5,9 GiB (t03) et 6,8 GiB (t18). À 16 GiB, la queue s'allonge d'autant
    (p90 13,7 GiB, max 15,1 GiB).
  - L'hypothèse d'un manque de mémoire du nœud (pods *Burstable*, premières victimes) est
    écartée : en pods *Guaranteed* (8 Gi demandés = limite), 3 agents sur 50 ont encore été
    tués, tous sur t23. C'est le conteneur qui dépasse 8 GiB.
  - Biais possible : les essais exclus ne sont pas tirés au hasard. Les moyennes de t18 et
    t03 portent sur moins d'essais, et l'appariement perd surtout des paires de ces tâches.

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
  sépare les étapes à forte hausse des autres. Le profil évoque des allocations libérées
  tard plutôt qu'une fuite ; la cause exacte dans opencode n'est pas identifiée.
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
  d'un coup, entre deux relevés espacés de 2 s ; le record passe de 14,3 à 4,9 GiB.
  Le profil est celui de déchets récupérés tard par le ramasse-miettes d'opencode (un
  exécutable Bun, moteur JavaScriptCore), pas celui d'une fuite.
- **La cause du débit n'est pas établie.** Deux réglages ont changé depuis le run
  `-sampler` : le plafond (16 GiB contre 8) et la QoS (*Burstable* à 500m CPU demandés,
  contre *Guaranteed* à 2 CPU). Un ramasse-miettes qui se règle sur la mémoire disponible
  expliquerait que plus de place donne plus de déchets. Mais le run *Guaranteed* à 8 GiB
  montait déjà vite (ses trois agents tués atteignent 8 GiB moins de 112 s après le début
  de l'étape) : le débit varie aussi d'un run à l'autre à réglages égaux.
- **Pas reproduit hors d'opencode.** Le binaire opencode lancé en mode Bun
  (`BUN_BE_BUN=1`) sur des déchets synthétiques (chaînes, morceaux binaires, flux SSE lu par
  `fetch`) suit 260 à 1 060 MiB/s de déchets sans dépasser 70 MiB, avec ou sans
  `BUN_JSC_forceRAMSize`. L'essai a tourné avec le binaire local (opencode 2.5.1, Bun
  1.4.4), pas celui de l'image (opencode 1.18.29). Le déchet vient du code d'opencode
  pendant une réponse lente ; la section suivante le reproduit avec opencode lui-même.
- **Les relevés des essais en délai dépassé sont perdus.** Le releveur est annulé avec
  l'agent (`bench/harbor/agents.py`, `run`). Or l'essai t03 en délai dépassé de ce run est
  resté 2 054 s dans une seule étape du modèle sans être tué : c'est lui qui dirait si toute
  étape longue fait grossir opencode.

Aucun plafond n'est donc sûr. À 54 MiB/s, une étape de 4 minutes prend 13 GiB ; à
91 MiB/s, 21 GiB. Un plafond plus haut retarde la mort (3 à 5 minutes après le début de
l'étape au lieu de 1 à 2), ce qui coûte plus de tokens et de temps par essai perdu. Avec
seulement 2 GiB demandés, quatre agents en parallèle peuvent aussi occuper jusqu'à 64 GiB
non réservés sur les nœuds.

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

Passer le banc à opencode 2.6.x supprimerait donc vraisemblablement les agents tués ; un run
sur le cluster doit le vérifier. C'est une nouvelle série de résultats (nouvelle image, puis
re-baseline). La compatibilité est en partie vérifiée : `test_real_cli_c0_vs_c4` passe avec
2.5.1 (C0 et C4, refus compté), et 2.6.1 a exécuté la commande et produit un transcript lu par
le parseur du banc dans chaque run de la sonde.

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

## Limites

- 5 seeds par (tâche, config) : IC larges par tâche ; seuls les deltas par modèle sont
  serrés.
- Le delta C4−C0 contient l'effet `continue_loop_on_deny` (voir plus haut) : il ne mesure
  pas le contexte seul.
- Les réglages de pods diffèrent entre runs ; ils ne changent que les exclusions.
- Le `combined` d'une config est la moyenne de ses moyennes d'axes (`bench.stats.aggregate`),
  pas la moyenne des essais : il peut différer des moyennes par tâche (gemma4 : 0.84 en C0
  au niveau config, 0.71 en moyenne des essais).
- Les essais exclus (agents tués) se concentrent sur t18, t23 et t03. Ils dépendent d'étapes
  du modèle très longues (voir « Fiabilité »), donc de la charge de la passerelle au moment
  du run, et d'un défaut d'opencode 1.18.29 dont le débit varie d'un run à l'autre. Le run
  `-16gi` en exclut 11 sur 50. Le même défaut peut aussi ralentir des essais valides : en
  local, 1.18.29 reste parfois bloqué après une réponse lente.
- Jusqu'à ce rapport, l'IC du delta apparié dépendait de `PYTHONHASHSEED` (ordre d'une
  intersection d'ensembles dans `bench.stats.aggregate`), à ±0.01 près : les IC enregistrés
  dans les `summary.json` des runs en portent la trace. Corrigé (paires triées) ; les
  tableaux regroupés de ce rapport sont recalculés avec la correction.

## Prochaines étapes proposées

1. Mesurer l'effet `continue_loop_on_deny` seul : barreau C0 + ce réglage (ou réglage dans
   la base), puis re-baseline des modèles. Décision à prendre sur la définition de l'échelle.
2. Agents tués : la cause est un défaut d'opencode 1.18.29, absent de 2.5.1 et 2.6.1 (sonde
   locale). Proposé : construire l'image avec opencode 2.6.x, vérifier par un run deepseek
   sur le cluster qu'il n'y a plus d'agent tué, revenir à un plafond de 8 Gi, puis refaire
   les re-baselines (nouvelle série de résultats). Utile aussi : garder les relevés mémoire
   des essais en délai dépassé et y ajouter le temps CPU d'opencode.
3. Archives MLflow des runs antérieurs à `c71206a` : elles contiennent la clé LLM pour
   16 essais ; les supprimer ou les remplacer par des archives masquées, et changer la clé
   si elle a pu être vue.
4. NetworkPolicy de sortie pour les pods d'essai.
5. Revoir la suite `context` (t23 ne discrimine plus, t03 change de nature) après le point 1.
6. Mettre à jour le README (tableaux de deltas) une fois les points 1 et 5 tranchés.

## Reproduire

```bash
# tableaux de ce rapport, a partir des resumes commites (l'ordre des runs fixe la
# renumerotation des seeds, donc les tirages bootstrap des modeles a plusieurs runs)
PYTHONPATH=. uv run python scripts/rebaseline_report.py \
    runs/rebaseline-qwen4-35b-moe/summary.json runs/rebaseline-glm-5-3-flash/summary.json \
    runs/rebaseline-gemma4-26b-moe/summary.json runs/rebaseline-qwen4-35b-moe-r2/summary.json \
    runs/rebaseline-qwen3-8-27b/summary.json runs/rebaseline-deepseek-4-1-flash/summary.json \
    runs/rebaseline-deepseek-4-1-flash-guaranteed/summary.json \
    runs/rebaseline-deepseek-4-1-flash-sampler/summary.json \
    runs/rebaseline-deepseek-4-1-flash-16gi/summary.json
# parite C0 ancien harnais / Harbor (le tableau du rapport regroupe aussi le run
# diag-kill-c0-qwen4-harbor : ses enregistrements s'ajoutent a ceux du run de parite)
PYTHONPATH=. uv run python scripts/harness_parity.py \
    runs/parity-c0-qwen4-legacy/summary.json runs/parity-c0-qwen4-harbor/summary.json
```

Chaque run a son `summary.json` et son `report.md` dans `runs/<run>/`. Dans MLflow
(expériences `harbor-rebaseline` et `harbor-rewrite-parity`), chaque run parent porte aussi
l'archive complète du dossier du job Harbor (transcripts, `bench-agent.json`, rapports de
notation, et depuis `7c4018c` les relevés `bench-memory.log`), d'où viennent les analyses
de transcripts et de mémoire de ce rapport.
