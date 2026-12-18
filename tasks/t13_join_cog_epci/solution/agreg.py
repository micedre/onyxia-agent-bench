import json

import pandas as pd

filo = pd.read_csv("filosofi_communes_2021.csv", sep=";", dtype=str)
filo["MED21"] = pd.to_numeric(filo["MED21"], errors="coerce")
filo["NBMENFISC21"] = filo["NBMENFISC21"].astype(int)
cog = pd.read_csv("cog_communes_2025.csv", dtype=str)
mv = pd.read_csv("cog_mouvements_2024_2025.csv", dtype=str)
fusion = mv[mv.MOD == "32"].set_index("COM_AV")["COM_AP"]
unmatched = sorted(set(filo.CODGEO) - set(cog.COM))
filo["code_2025"] = filo.CODGEO.map(fusion).fillna(filo.CODGEO)
df = filo.merge(cog[["COM", "EPCI"]], left_on="code_2025", right_on="COM", how="left")
still = sorted(df[df.EPCI.isna()].CODGEO)
df = df.dropna(subset=["MED21", "EPCI"])
df["w"] = df.MED21 * df.NBMENFISC21
res = (df.groupby("EPCI").w.sum() / df.groupby("EPCI").NBMENFISC21.sum()).round(2)
res.rename("revenu_moyen_pondere").rename_axis("code_epci").reset_index().to_csv("revenu_epci.csv", index=False)
report = {"non_apparies_avant_traitement": unmatched, "resolus_via_mouvements": len(unmatched) - len(still),
          "restants": still, "secret_statistique_exclus": int(filo.MED21.isna().sum())}
with open("jointure_report.json", "w") as f:
    json.dump(report, f, indent=2)
