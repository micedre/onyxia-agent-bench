import pandas as pd
from analyse_bas_revenus import part_sous_seuil


def test_part():
    df = pd.DataFrame({"code_departement": ["01", "01", "2A"], "revenu_disponible_median": [10000, 30000, 5000]})
    r = part_sous_seuil(df, seuil=19500)
    assert r["01"] == 0.5 and r["2A"] == 1.0
