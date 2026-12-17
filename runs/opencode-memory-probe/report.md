# Sonde mémoire opencode : réponse lente du modèle (17 décembre 2026)

Produit par `scripts/opencode_memory_probe.py` sur le poste de développement local : `opencode run` lancé comme le banc (`BenchOpenCode`), contre le faux modèle de `tests/fake_llm.py` (option `pace`) dont la première réponse outillée dure `durée` secondes. RSS et CPU des processus opencode relevés toutes les 0,5 s ; plafond de sécurité 6 GiB. Série `matrix` : trois versions × scénarios ; série `repeat` : cas en croissance rejoués. Analyse : `docs/harbor-rebaseline-report.md`, section « Fiabilité ».

Scénarios : `reasoning` (raisonnement lent puis longue commande par morceaux de 4 caractères), `silent` (rien jusqu'à la fin), `keepalive` (commentaire SSE et delta vide toutes les 100 ms), `fast` (même contenu que `reasoning` en 2 s).

| version | scénario | config | série | durée (s) | issue | RSS au début de la réponse (MiB) | pic pendant la réponse (MiB) | montée (MiB/s) | CPU pendant la réponse (s) | plus forte chute (MiB) | tours | appels d'outil |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1.18.29 | reasoning | C0 | matrix | 129.9 | plafond 6 GiB | 715 | 6146 | 42.66 | 135.1 | 1593 | 0 | 0 |
| 1.18.29 | reasoning | C0 | repeat | 122.5 | plafond 6 GiB | 712 | 6200 | 45.49 | 121.8 | 658 | 0 | 0 |
| 2.5.1 | reasoning | C0 | matrix | 180.0 | fini | 544 | 549 | 8.45 | 7.1 | 414 | 2 | 1 |
| 2.6.1 | reasoning | C0 | matrix | 180.0 | fini | 536 | 541 | 8.92 | 9.0 | 428 | 2 | 1 |
| 1.18.29 | silent | C0 | matrix | 90.6 | plafond 6 GiB | 680 | 6145 | 60.23 | 91.3 | 220 | 0 | 0 |
| 1.18.29 | silent | C0 | repeat | 180.0 | bloqué (arrêté 2 min après la réponse) | 690 | 4236 | 19.67 | 184.1 | 1756 | 0 | 0 |
| 2.5.1 | silent | C0 | matrix | 180.0 | fini | 546 | 513 | -66.73 | 2.7 | 420 | 2 | 1 |
| 2.6.1 | silent | C0 | matrix | 180.0 | fini | 536 | 518 | -36.17 | 2.8 | 425 | 2 | 1 |
| 1.18.29 | keepalive | C0 | matrix | 180.0 | bloqué (arrêté 2 min après la réponse) | 715 | 4498 | 30.5 | 188.7 | 1404 | 0 | 0 |
| 1.18.29 | keepalive | C0 | repeat | 180.0 | bloqué (arrêté 2 min après la réponse) | 720 | 4564 | 32.34 | 188.0 | 1361 | 0 | 0 |
| 2.5.1 | keepalive | C0 | matrix | 180.0 | fini | 520 | 522 | 4.02 | 5.6 | 432 | 2 | 1 |
| 2.6.1 | keepalive | C0 | matrix | 180.0 | fini | 569 | 536 | -64.72 | 5.0 | 343 | 2 | 1 |
| 1.18.29 | fast | C0 | matrix | 2.0 | fini | 683 | 702 | 18.95 | 2.6 | 714 | 2 | 1 |
| 2.5.1 | fast | C0 | matrix | 2.0 | fini | 542 | 558 | 32.31 | 1.6 | 561 | 2 | 1 |
| 2.6.1 | fast | C0 | matrix | 2.0 | fini | 575 | 604 | 18.93 | 1.5 | 595 | 2 | 1 |
| 1.18.29 | reasoning | C4 | matrix | 180.0 | bloqué (arrêté 2 min après la réponse) | 695 | 2837 | 34.61 | 185.5 | 1389 | 0 | 0 |
| 1.18.29 | reasoning | C4 | repeat | 155.0 | plafond 6 GiB | 713 | 6149 | 35.51 | 156.4 | 983 | 0 | 0 |
| 2.5.1 | reasoning | C4 | matrix | 180.0 | fini | 520 | 522 | 4.66 | 6.9 | 415 | 2 | 1 |
| 2.6.1 | reasoning | C4 | matrix | 180.0 | fini | 516 | 534 | 35.27 | 6.5 | 426 | 2 | 1 |

La « montée » est (pic − début) / temps jusqu'au pic : elle n'a de sens que pour les runs qui grossissent (pour les autres, quelques MiB sur quelques secondes).
