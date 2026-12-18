import pandas as pd

df = pd.read_csv("dvf_2023_dep33_69.csv", dtype={"code_commune": str})
v = df[(df.nature_mutation == "Vente") & (df.type_local == "Appartement")]
res = v.groupby("code_commune").id_mutation.nunique().rename("nb_ventes").reset_index()
res.to_csv("ventes_appartements_commune.csv", index=False)
