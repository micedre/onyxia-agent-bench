"""Masquage des valeurs secretes dans ce qui quitte le poste ou le pod Argo : archive du job
envoyee a MLflow, resume et rapport, parametres des runs.

Le pod agent recoit sa cle LLM (opencode en a besoin) ; quand l'agent affiche son
environnement (`env | sort`), la cle s'ecrit dans son transcript, puis dans les fichiers de
l'essai rapatries par Harbor (16 essais sur 250 au re-baseline de la phase 6). Chaque valeur
des variables `SECRET_VALUE_KEYS` presentes dans l'environnement du processus est remplacee
par `<masque:NOM>` : seul le NOM apparait, jamais la valeur, ni dans les fichiers ni dans les
messages.

Limite : une valeur stockee compressee (objets git du workspace, fichiers .gz) n'est pas vue.
"""
from __future__ import annotations

import json
import os
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO

# Valeurs a masquer : les cles de l'agent (common.ALLOWED_SECRET_KEYS, sans les URL de
# passerelle, publiques) et, par prudence, les identifiants que seul l'orchestrateur detient.
SECRET_VALUE_KEYS = frozenset({
    "OPENCODE_ONYXIA_API_KEY", "OPENCODE_CUSTOM_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY",
    "MLFLOW_TRACKING_PASSWORD", "MLFLOW_TRACKING_TOKEN",
    "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
})
MIN_SECRET_LEN = 8          # plus court : risque de masquer du texte ordinaire
CHUNK = 1 << 20
SPOOL_MAX = 8 << 20         # au-dela, la copie masquee d'un fichier passe sur disque


def token(name: str) -> str:
    return f"<masque:{name}>"


class Redactor:
    """Remplace des valeurs secretes ; compte les occurrences (`count`) et les fichiers
    touches (`files`), sans jamais garder de trace des valeurs hors de l'objet."""

    def __init__(self, secrets: Mapping[str, str]) -> None:
        pairs: set[tuple[str, str]] = set()
        for name, value in secrets.items():
            if not value or len(value) < MIN_SECRET_LEN:
                continue
            # telle quelle, et echappee comme dans une chaine JSON (transcripts NDJSON)
            for variant in (value, json.dumps(value)[1:-1]):
                pairs.add((variant, token(name)))
        # la plus longue d'abord : une valeur contenue dans une autre ne la coupe pas
        self._text = sorted(pairs, key=lambda p: (-len(p[0]), p[1]))
        self._bytes = [(s.encode(), t.encode()) for s, t in self._text]
        self._keep = max((len(s) for s, _ in self._bytes), default=1) - 1
        self.count = 0
        self.files = 0

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Redactor:
        env = os.environ if environ is None else environ
        return cls({k: env[k] for k in SECRET_VALUE_KEYS if env.get(k)})

    def __bool__(self) -> bool:
        return bool(self._text)

    def text(self, s: str) -> str:
        for secret, tok in self._text:
            if secret in s:
                self.count += s.count(secret)
                s = s.replace(secret, tok)
        return s

    def _sub(self, data: bytes) -> tuple[bytes, int]:
        n = 0
        for secret, tok in self._bytes:
            c = data.count(secret)
            if c:
                n += c
                data = data.replace(secret, tok)
        return data, n

    def stream(self, src: BinaryIO, dst: BinaryIO) -> int:
        """Copie src dans dst en masquant, par blocs ; les `_keep` derniers octets d'un bloc
        sont gardes pour le suivant, une valeur a cheval sur deux blocs est donc vue."""
        n = 0
        buf = b""
        while chunk := src.read(CHUNK):
            buf, c = self._sub(buf + chunk)
            n += c
            cut = max(len(buf) - self._keep, 0)
            dst.write(buf[:cut])
            buf = buf[cut:]
        buf, c = self._sub(buf)
        dst.write(buf)
        n += c
        self.count += n
        self.files += bool(n)
        return n

    def archive(self, src_dir: Path, archive: Path) -> None:
        """tar.gz de `src_dir` (sous son nom), fichiers reguliers masques ; liens et dossiers
        tels quels, sans suivre les liens."""
        with tarfile.open(archive, "w:gz") as tf:
            tf.addfile(tf.gettarinfo(str(src_dir), src_dir.name))
            for root, dirs, files in os.walk(src_dir):
                dirs.sort()
                for name in sorted(dirs + files):
                    path = Path(root) / name
                    arcname = f"{src_dir.name}/{path.relative_to(src_dir).as_posix()}"
                    info = tf.gettarinfo(str(path), arcname)
                    if info is None:          # socket : rien a archiver
                        continue
                    if not info.isreg():
                        tf.addfile(info)
                        continue
                    with path.open("rb") as f, \
                            tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX) as tmp:
                        self.stream(f, tmp)
                        info.size = tmp.tell()
                        tmp.seek(0)
                        tf.addfile(info, tmp)

    def summary(self) -> str:
        return f"{self.count} valeur(s) secrete(s) masquee(s) dans {self.files} fichier(s)"
