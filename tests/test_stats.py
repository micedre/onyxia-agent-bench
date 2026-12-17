"""bench.stats.aggregate : resultats reproductibles d'un processus a l'autre."""
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_SCRIPT = """
import json, random
from bench.stats import aggregate
rng = random.Random(7)
records = [{"task": f"t{t:02d}_tache", "config": cfg, "seed": s, "status": "ok",
            "axis_scores": {"functional": round(rng.random(), 3),
                            "combined": round(rng.random(), 3)}}
           for t in range(12) for s in range(5) for cfg in ("C0", "C4")]
print(json.dumps(aggregate(records)["delta_combined_paired"]))
"""


def _paired_delta(hash_seed: str) -> dict:
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(REPO)}
    out = subprocess.run([sys.executable, "-c", _SCRIPT], env=env, capture_output=True,
                         text=True, check=True, cwd=REPO).stdout
    return json.loads(out)


def test_paired_delta_ci_does_not_depend_on_string_hashing():
    """Les paires (tache, seed) viennent d'une intersection d'ensembles, dont l'ordre suit le
    hachage des chaines ; le bootstrap tire selon cet ordre. Sans tri, l'IC change avec
    PYTHONHASHSEED (constate en phase 6 : ±0.01 sur un meme jeu de runs)."""
    results = [_paired_delta(h) for h in ("0", "1", "2", "3")]
    assert results[0]["n"] == 60
    assert all(r == results[0] for r in results[1:])
