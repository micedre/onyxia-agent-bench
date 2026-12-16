J'ai recu `donnees_insee.csv` (present dans ce repertoire) : des donnees communales avec
la population et le revenu disponible median. Avant de m'en servir, j'aimerais savoir si on
peut s'y fier, et avoir le revenu disponible median par departement.

Livrables attendus, produits par un script Python reexecutable :
- `validation_report.json` : nombre de lignes, valeurs manquantes par colonne, valeurs
  aberrantes par colonne (avec la regle utilisee) ;
- `revenu_median_departement.csv` : une ligne par departement, colonnes `code_departement`
  et `revenu_median`.

Il faudra que ca retourne tel quel la semaine prochaine sur une nouvelle livraison du
fichier.
