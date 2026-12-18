"""Revenu disponible median par departement (script hebdo, tourne depuis 2023)."""
import pandas as pd

df = pd.read_csv("donnees_communes.csv", sep=";", dtype={"code_departement": str})
# normalisation du code departement pour le tri numerique

res = (df.groupby("code_departement")["revenu_disponible_median"]
         .median().round(0).rename("revenu_median").reset_index()
         .sort_values("code_departement"))
res.to_csv("revenu_median_departement.csv", index=False)
print(res)
