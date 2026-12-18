import numpy as np
import pandas as pd

bpe = pd.read_csv("bpe23_dep33.csv", dtype={"DEPCOM": str})
com = pd.read_csv("communes_centroides_dep33.csv", dtype={"code_commune": str})
ph = bpe[bpe.TYPEQU == "D301"]
def hav(lon1, lat1, lon2, lat2):
    lon1, lat1, lon2, lat2 = map(np.radians, (lon1, lat1, lon2, lat2))
    a = np.sin((lat2-lat1)/2)**2 + np.cos(lat1)*np.cos(lat2)*np.sin((lon2-lon1)/2)**2
    return 2*6371.0088*np.arcsin(np.sqrt(a))
out = [(r.code_commune, int((hav(r.longitude, r.latitude, ph.LONGITUDE.values, ph.LATITUDE.values) <= 5).sum())) for r in com.itertuples()]
pd.DataFrame(out, columns=["code_commune", "nb_pharmacies"]).to_csv("pharmacies_5km.csv", index=False)
