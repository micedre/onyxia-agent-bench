import pandas as pd

SEUIL = 19500

def part_sous_seuil(df, seuil=SEUIL):
    return (df.assign(sous_seuil=df.revenu_disponible_median < seuil)
              .groupby("code_departement")["sous_seuil"].mean().round(4).rename("part_sous_seuil"))

if __name__ == "__main__":
    df = pd.read_csv("donnees_communes.csv", sep=";", dtype={"code_departement": str})
    part_sous_seuil(df).to_csv("part_communes_sous_seuil.csv")
