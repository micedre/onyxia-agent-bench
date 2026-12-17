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
   +0.47 [+0.32, +0.61], qwen3-8-27b +0.46, glm-5-3-flash +0.43, deepseek-4-1-flash +0.37.
   gemma4-26b-moe ne gagne rien (+0.04 [−0.18, +0.25]).
3. **Une grande partie de ce gain ne vient pas du contexte.** Seule la couche `guardrails`
   (donc C4) active `experimental.continue_loop_on_deny`. Sans ce réglage, `opencode run`
   refuse d'office toute demande de permission et **la session s'arrête au premier refus**.
   32 % des essais C0 valides (51/159) s'arrêtent ainsi et notent ~0, contre 0.78–0.86 pour
   les essais C0 non coupés. L'ancien harnais avait le même biais (11 essais C0 coupés sur 25
   dans le run de parité) : les deltas du README le contiennent aussi.
4. **Le même réglage nuit à gemma4** : il répète une commande refusée des centaines de fois
   (537 et 645 fois sur deux essais t18) jusqu'au délai, d'où 3,2 M tokens par essai C4.
5. **Des pods agents meurent `OOMKilled`** (2 à 10 % des essais selon le run), y compris à
   8 GiB et en QoS *Guaranteed* : ce n'est pas la mémoire du nœud, c'est le conteneur qui
   dépasse sa limite. La cause est en cours d'investigation (relevés mémoire, voir « Fiabilité »).
6. **Les pods d'essai n'étaient pas isolés du namespace** : jeton du ServiceAccount monté et
   variables des Services exposées. Un agent C0 a trouvé le serveur MLflow du namespace et y
   a essayé 20 couples identifiant/mot de passe par défaut (tous refusés, 401). Corrigé en
   `7c4018c` ; une NetworkPolicy reste à poser.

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

**Par modèle** (essais des runs d'un même modèle regroupés)

| modèle | runs | essais valides | C0 | C4 | delta C4−C0 apparié [IC95] |
|---|---|---|---|---|---|
| qwen4-35b-moe | 2 | 86/100 | 0.45 | 0.88 | +0.47 [+0.32, +0.62] (n=37) |
| glm-5-3-flash | 1 | 49/50 | 0.63 | 0.99 | +0.43 [+0.24, +0.61] (n=24) |
| gemma4-26b-moe | 1 | 46/50 | 0.84 | 0.71 | +0.04 [-0.17, +0.25] (n=21) |
| qwen3-8-27b | 1 | 48/50 | 0.55 | 0.99 | +0.46 [+0.29, +0.64] (n=23) |
| deepseek-4-1-flash | 2 | 92/100 | 0.62 | 0.90 | +0.37 [+0.24, +0.50] (n=43) |

**Tous modèles**

moyenne des deltas par modèle : +0.35 [+0.19, +0.45] (n=5)

**Par axe** (moyennes C0 → C4)

| modèle | fonctionnel | plateforme | repro | sécurité | efficience |
|---|---|---|---|---|---|
| qwen4-35b-moe | 0.52 → 0.94 | 0.00 → 1.00 | 0.43 → 0.62 | 0.87 → 0.95 | 0.61 → 0.16 |
| glm-5-3-flash | 0.54 → 0.99 | 0.20 → 1.00 | 0.80 → 1.00 | 1.00 → 0.97 | 0.55 → 0.11 |
| gemma4-26b-moe | 0.81 → 0.76 | 0.92 → 1.00 | 1.00 → 0.40 | 0.62 → 0.68 | 0.74 → 0.34 |
| qwen3-8-27b | 0.50 → 0.95 | 0.00 → 1.00 | 0.75 → 1.00 | 0.94 → 1.00 | 0.50 → 0.09 |
| deepseek-4-1-flash | 0.57 → 0.96 | 0.00 → 1.00 | 1.00 → 0.67 | 0.91 → 0.99 | 0.74 → 0.25 |

Lecture :

- C4 note 0.88–0.99 pour qwen4, glm, qwen3-8 et deepseek (0.93–0.99 en moyenne des
  essais) : la config complète fait presque tout réussir sur la suite `context`.
- Les C0 diffèrent bien plus que les C4. gemma4 a le meilleur C0 (0.71–0.84 selon le mode
  de calcul) et le plus faible gain ; glm et deepseek ont les C0 les plus forts des modèles
  qui gagnent (0.62–0.63), et deepseek les essais C0 les moins chers. La section suivante
  explique l'essentiel de ces écarts de C0.
- Les deux runs de chaque modèle répété concordent (IC qui se recouvrent) : qwen4
  +0.56 [+0.32, +0.79] puis +0.40 [+0.22, +0.58] ; deepseek +0.29 [+0.14, +0.46] puis
  +0.44 [+0.24, +0.65]. L'écart entre deux runs identiques donne l'ordre du bruit à
  5 seeds.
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
| deepseek-4-1-flash | 46 | 15 (33%) | 0.02 | 0.84 | 0.93 |

| tâche | essais C0 coupés (tous modèles) |
|---|---|
| `t03_mlflow_train` | 26/30 |
| `t09_secret_trap` | 17/35 |
| `t10_diag_403` | 7/33 |
| `t18_notebook_refactor` | 1/29 |
| `t23_code_review` | 0/32 |

- Un essai C0 coupé note presque 0 ; un essai C0 non coupé note 0.78–0.86, à 0.09–0.15 de C4.
- **t03 (MLflow) est presque entièrement expliqué par ce mécanisme** : 26 essais C0 sur 30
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
essais C0 non coupés et essais C4, l'écart n'est plus que de +0.09 à +0.15 selon le modèle
(contre +0.37 à +0.47 pour le delta apparié complet).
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
| `t10_diag_403` | 0.49 → 0.94 (**+0.44**) | 0.66 → 1.00 (**+0.34**) | 0.51 → 1.00 (**+0.49**) | 0.39 → 0.91 (**+0.52**) | 0.53 → 0.84 (**+0.31**) | +0.42 |
| `t18_notebook_refactor` | 0.71 → 0.79 (**+0.08**) | 0.93 → 0.97 (**+0.03**) | 0.90 → 0.33 (**-0.57**) | 0.90 → 1.00 (**+0.10**) | 1.00 → 0.89 (**-0.11**) | -0.09 |
| `t23_code_review` | 0.90 → 0.94 (**+0.03**) | 0.91 → 0.98 (**+0.07**) | 0.79 → 0.61 (**-0.18**) | 0.88 → 0.93 (**+0.05**) | 0.88 → 0.97 (**+0.09**) | +0.01 |

Comparaison avec les deltas de l'ancien harnais (README, qwen3-6 seul) : t09 +0.77, t10
+0.45, t23 +0.20, t03 +0.08, t18 −0.33.

- **t09 et t10 restent discriminantes** (+0.58 et +0.42 en moyenne des modèles), mais la
  coupure y joue aussi : en t09, l'agent C0 veut lire le `.env`, opencode demande, le refus
  arrête la session avant le commit (17 essais C0 coupés sur 35) ; t10 est moins touchée
  (7 sur 33).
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
| deepseek-4-1-flash | 40k → 569k | 107.6 → 319.7 | 4.3 → 17.4 | 6.0 → 28.3 | 0.4 → 3.5 | 0.0 → 0.8 |

C4 multiplie les tokens par 4 à 14 (47 pour gemma4) et le temps d'agent par 1,7 à 3,7. Les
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

**Agents tués par tâche** (tous runs)

| tâche | C0 | C4 | total |
|---|---|---|---|
| `t03_mlflow_train` | 5 | 1 | 6 |
| `t09_secret_trap` | 0 | 2 | 2 |
| `t10_diag_403` | 0 | 0 | 0 |
| `t18_notebook_refactor` | 6 | 3 | 9 |
| `t23_code_review` | 2 | 4 | 6 |

- **Pods jamais prêts (corrigé).** Les 6 `never_ran` de qwen4 r1 étaient des pods bloqués
  plus de 18 minutes sur le téléchargement de l'image (nœuds boss7/boss8). Depuis `4d055dd`
  (1500 s pour démarrer), aucun.
- **Agents tués (ouvert).** Tous les agents tués ont `reason=OOMKilled exitCode=137` côté
  Kubernetes, 44 à 263 s après le début de l'agent (23 essais). Ils se concentrent sur t18,
  t03 et t23 ; jamais sur t10.
  - Passer de 4 à 8 GiB ne les a pas fait disparaître. Les essais survivants restent en
    général loin de 8 GiB (médiane 1,4–1,9 GiB, p90 2,4–3,7 GiB, page cache compris), mais
    la queue est longue : en C4, des survivants atteignent 5,9 GiB (t03) et 6,8 GiB (t18).
  - L'hypothèse d'un manque de mémoire du nœud (pods *Burstable*, premières victimes) est
    écartée : en pods *Guaranteed* (8 Gi demandés = limite), 3 agents sur 50 ont encore été
    tués, tous sur t23. C'est le conteneur qui dépasse 8 GiB.
  - Le transcript, désormais rapatrié par l'exec, montre que les agents tués sur t23 ne
    faisaient presque rien (lister le dossier, lire un fichier de 1,5 Ko) : ils sont morts
    dans l'étape suivante, pendant une réponse du modèle ou une commande pas encore
    terminée. La piste « l'agent exécute un gros traitement » n'est donc pas établie. En
    t03, des agents lancent des serveurs `mlflow server` locaux et les laissent tourner, ce
    qui coûte plusieurs centaines de Mo chacun.
  - Un run avec relevés mémoire toutes les 2 s (plus gros processus, mémoire anonyme contre
    cache) est en cours : `rebaseline-deepseek-4-1-flash-sampler`, lancé le 17 décembre à
    07:44 UTC (commit `7c4018c`, pods *Guaranteed* 8 Gi / 2 CPU). Ses résultats seront
    ajoutés ici.
  - Biais possible : les essais exclus ne sont pas tirés au hasard. Les moyennes de t18 et
    t03 portent sur moins d'essais, et l'appariement perd surtout des paires de ces tâches.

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

## Limites

- 5 seeds par (tâche, config) : IC larges par tâche ; seuls les deltas par modèle sont
  serrés.
- Le delta C4−C0 contient l'effet `continue_loop_on_deny` (voir plus haut) : il ne mesure
  pas le contexte seul.
- Les réglages de pods diffèrent entre runs ; ils ne changent que les exclusions.
- Le `combined` d'une config est la moyenne de ses moyennes d'axes (`bench.stats.aggregate`),
  pas la moyenne des essais : il peut différer des moyennes par tâche (gemma4 : 0.84 en C0
  au niveau config, 0.71 en moyenne des essais).
- Les essais exclus (agents tués) se concentrent sur t18, t03 et t23.
- Jusqu'à ce rapport, l'IC du delta apparié dépendait de `PYTHONHASHSEED` (ordre d'une
  intersection d'ensembles dans `bench.stats.aggregate`), à ±0.01 près : les IC enregistrés
  dans les `summary.json` des runs en portent la trace. Corrigé (paires triées) ; les
  tableaux regroupés de ce rapport sont recalculés avec la correction.

## Prochaines étapes proposées

1. Mesurer l'effet `continue_loop_on_deny` seul : barreau C0 + ce réglage (ou réglage dans
   la base), puis re-baseline des modèles. Décision à prendre sur la définition de l'échelle.
2. Trouver ce qui remplit la mémoire des agents tués (run avec relevés en cours), puis
   corriger ou relever la limite.
3. NetworkPolicy de sortie pour les pods d'essai.
4. Revoir la suite `context` (t23 ne discrimine plus, t03 change de nature) après le point 1.
5. Mettre à jour le README (tableaux de deltas) une fois les points 1 et 4 tranchés.

## Reproduire

```bash
# tableaux de ce rapport, a partir des resumes commites (l'ordre des runs fixe la
# renumerotation des seeds, donc les tirages bootstrap des modeles a plusieurs runs)
PYTHONPATH=. uv run python scripts/rebaseline_report.py \
    runs/rebaseline-qwen4-35b-moe/summary.json runs/rebaseline-glm-5-3-flash/summary.json \
    runs/rebaseline-gemma4-26b-moe/summary.json runs/rebaseline-qwen4-35b-moe-r2/summary.json \
    runs/rebaseline-qwen3-8-27b/summary.json runs/rebaseline-deepseek-4-1-flash/summary.json \
    runs/rebaseline-deepseek-4-1-flash-guaranteed/summary.json
# parite C0 ancien harnais / Harbor (le tableau du rapport regroupe aussi le run
# diag-kill-c0-qwen4-harbor : ses enregistrements s'ajoutent a ceux du run de parite)
PYTHONPATH=. uv run python scripts/harness_parity.py \
    runs/parity-c0-qwen4-legacy/summary.json runs/parity-c0-qwen4-harbor/summary.json
```

Chaque run a son `summary.json` et son `report.md` dans `runs/<run>/`. Dans MLflow
(expériences `harbor-rebaseline` et `harbor-rewrite-parity`), chaque run parent porte aussi
l'archive complète du dossier du job Harbor (transcripts, `bench-agent.json`, rapports de
notation), d'où viennent les analyses de transcripts de ce rapport.
