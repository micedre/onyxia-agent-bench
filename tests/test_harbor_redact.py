"""Masquage des valeurs secretes (bench/harbor/redact.py) avant MLflow et dans les resumes."""
from __future__ import annotations

import io
import json
import os
import tarfile

from bench.harbor import redact
from bench.harbor.redact import Redactor, token

KEY = "sk-test-0123456789abcdef"            # fausse cle, jamais une vraie valeur
ODD = 'pa"ss\\word-42'                       # echappee differemment en JSON


def test_masks_plain_and_json_escaped_values_and_counts():
    red = Redactor({"OPENCODE_ONYXIA_API_KEY": KEY, "MLFLOW_TRACKING_PASSWORD": ODD,
                    "ANTHROPIC_API_KEY": "short"})
    line = json.dumps({"out": f"OPENCODE_ONYXIA_API_KEY={KEY}\nPWD={ODD}\nX=short"})
    out = red.text(line)
    assert KEY not in out and json.dumps(ODD)[1:-1] not in out
    assert token("OPENCODE_ONYXIA_API_KEY") in out and token("MLFLOW_TRACKING_PASSWORD") in out
    assert "X=short" in out                 # trop court pour etre masque sans risque
    assert json.loads(out)                  # le JSON reste valide
    assert red.count == 2


def test_from_env_reads_only_secret_values():
    red = Redactor.from_env({"OPENCODE_ONYXIA_API_KEY": KEY,
                             "OPENCODE_ONYXIA_BASE_URL": "https://llm.example.org/api"})
    out = red.text(f"{KEY} https://llm.example.org/api")
    assert out == f"{token('OPENCODE_ONYXIA_API_KEY')} https://llm.example.org/api"
    assert not Redactor.from_env({})


def test_stream_catches_a_value_split_across_chunks(monkeypatch):
    monkeypatch.setattr(redact, "CHUNK", 7)
    red = Redactor({"OPENCODE_ONYXIA_API_KEY": KEY})
    data = ("x" * 5 + KEY + "y" * 11 + KEY).encode()
    dst = io.BytesIO()
    assert red.stream(io.BytesIO(data), dst) == 2
    tok = token("OPENCODE_ONYXIA_API_KEY")
    assert dst.getvalue().decode() == "x" * 5 + tok + "y" * 11 + tok
    assert red.files == 1


def test_archive_masks_files_keeps_layout_and_leaves_the_job_untouched(tmp_path):
    job = tmp_path / "essai"
    agent = job / "t09__a1" / "agent"
    agent.mkdir(parents=True)
    transcript = agent / "bench-transcript.ndjson"
    transcript.write_text(json.dumps({"output": f"OPENCODE_ONYXIA_API_KEY={KEY}"}) + "\n")
    (job / "t09__a1" / "result.json").write_text("{}")
    (agent / "lien").symlink_to("bench-transcript.ndjson")
    red = Redactor({"OPENCODE_ONYXIA_API_KEY": KEY})
    archive = tmp_path / "essai.tar.gz"
    red.archive(job, archive)
    assert KEY in transcript.read_text()                 # l'original n'est pas modifie
    with tarfile.open(archive) as tf:
        names = set(tf.getnames())
        assert {"essai", "essai/t09__a1", "essai/t09__a1/result.json",
                "essai/t09__a1/agent/bench-transcript.ndjson",
                "essai/t09__a1/agent/lien"} <= names
        assert tf.getmember("essai/t09__a1/agent/lien").issym()
        body = tf.extractfile("essai/t09__a1/agent/bench-transcript.ndjson").read().decode()
    assert KEY not in body and token("OPENCODE_ONYXIA_API_KEY") in body
    assert json.loads(body)
    assert (red.count, red.files) == (1, 1)
    assert "1 valeur(s)" in red.summary() and KEY not in red.summary()


def test_archive_without_secret_matches_the_tree(tmp_path):
    job = tmp_path / "essai"
    (job / "a").mkdir(parents=True)
    payload = os.urandom(3000)
    (job / "a" / "bin").write_bytes(payload)
    archive = tmp_path / "x.tar.gz"
    Redactor({}).archive(job, archive)
    with tarfile.open(archive) as tf:
        assert tf.extractfile("essai/a/bin").read() == payload
