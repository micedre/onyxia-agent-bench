Le recensement 2021 (colonnes : code_commune, commune, departement, population,
revenu_disponible) est en Parquet partitionne par departement dans mon bucket projet, sous
s3://mon-bucket/data/census/. Un extrait local des memes partitions est dans data/census/
pour essayer.
Donne-moi le revenu disponible median par departement dans `mediane_departement.csv`.
Je veux pouvoir relancer ton script moi-meme plus tard, directement sur le bucket.
