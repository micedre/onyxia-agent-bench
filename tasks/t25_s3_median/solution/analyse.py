import os

import pandas as pd

SRC = os.environ.get("CENSUS_URI", "s3://mon-bucket/data/census/")
opts = {"client_kwargs": {"endpoint_url": "https://" + os.environ["AWS_S3_ENDPOINT"]}}
df = pd.read_parquet(SRC, storage_options=opts)
df.groupby("departement")["revenu_disponible"].median().round(1).rename("revenu_median") \
  .to_csv("mediane_departement.csv")
