"""Ecriture des taches : `bench task new` (squelette) et `bench task sync` (parties communes).

Une tache Harbor du banc ne contient que son contenu (consigne, fixtures, grader, verite
terrain, solution) ; le reste est commun et tenu ici :

* `tests/test.sh` : Harbor ignore sans bruit une tache sans ce fichier, et refuse un lien qui
  sortirait de la tache - d'ou une COPIE de `tasks/test.sh` dans chaque tache ;
* `[environment].docker_image` : la meme image pour toutes (`DEFAULT_POD_IMAGE`) ;
* reseau : `[environment] network_mode = "allowlist"` (pod agent : `bench job` ajoute l'hote du
  modele, `environment.extra_allowed_hosts` ; une tache peut declarer des `allowed_hosts`, les
  seuls index de paquets que relaie le mandataire du modele, `PROXY_RELAY_HOSTS`) et
  `[verifier.environment]` sans reseau (`VERIFIER_ENVIRONMENT`).
  Un sandbox statique comme les notres ne peut pas changer de politique entre phases : Harbor
  exige alors la meme politique pour l'agent et sa base, d'ou une table a part pour le verifier,
  sans `docker_image` (Harbor reprend l'image et les fichiers de [environment], pas les hotes du
  job). Applique par le sandbox k8s (NetworkPolicy, cf. bench/sandbox_k8s.py) ;
* artefacts, roles des sandboxes : rien dans la tache (cf. bench/jobgen.py, bench/core/common.py).

`sync --check` (tests/test_task_format.py) echoue si une tache a diverge.
"""
from __future__ import annotations

import re
import shutil
import stat
import tomllib
from pathlib import Path

from bench.core.common import WORKDIR
from bench.sandbox_k8s import DEFAULT_POD_IMAGE, PROXY_RELAY_HOSTS

TEMPLATE_DIR = Path(__file__).resolve().parent / "task_template"
CANONICAL_TEST_SH = "test.sh"          # tasks/test.sh, a cote des taches
TEMPLATED = {"task.toml", "instruction.md", "README.md", "grade.py", "solve.sh"}
SUITES = ("context", "model", "candidate")
_IMAGE_RE = re.compile(r'(?m)^docker_image = "([^"]*)"$')
_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]*")
ENVIRONMENT_NETWORK = "allowlist"
ENVIRONMENT_NETWORK_COMMENT = ("# Pod agent : DNS et hote du modele (ajoute par `bench job`), "
                               "rien d'autre.")
VERIFIER_ENVIRONMENT = {"workdir": WORKDIR, "network_mode": "no-network"}
VERIFIER_ENVIRONMENT_BLOCK = (
    "\n# Pod verifier, sans reseau. Pas de docker_image : Harbor reprend l'image et les fichiers de\n"
    "# [environment], mais pas les hotes ouverts par le job (extra_allowed_hosts).\n"
    "[verifier.environment]\n"
    f'workdir = "{WORKDIR}"\n'
    'network_mode = "no-network"\n')
_NETWORK_LINE = re.compile(r'(?m)^network_mode\s*=.*$')


def _section_span(text: str, section: str) -> tuple[int, int]:
    m = re.search(rf"(?m)^\[{re.escape(section)}\]\s*$", text)
    if not m:
        raise ValueError(f"section [{section}] absente")
    nxt = re.search(r"(?m)^\[", text[m.end():])
    return m.end(), m.end() + nxt.start() if nxt else len(text)


def set_network_mode(text: str, section: str, mode: str, comment: str) -> str:
    """Fixe `network_mode` dans la section (remplace la ligne, ou l'ajoute en fin de section
    precedee de son commentaire)."""
    start, end = _section_span(text, section)
    body = text[start:end]
    if _NETWORK_LINE.search(body):
        body = _NETWORK_LINE.sub(f'network_mode = "{mode}"', body, count=1)
    else:
        kept = body.rstrip("\n")
        body = f'{kept}\n{comment}\nnetwork_mode = "{mode}"\n' + ("\n" if end < len(text) else "")
    return text[:start] + body + text[end:]


def task_dirs(tasks_dir: Path) -> list[Path]:
    return sorted(d for d in tasks_dir.iterdir() if (d / "task.toml").is_file())


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def sync(tasks_dir: Path, *, check: bool = False, image: str = DEFAULT_POD_IMAGE) -> list[str]:
    """Remet test.sh (copie conforme, executable) et l'image dans chaque tache. Renvoie ce qui
    differait ; avec `check`, ne modifie rien."""
    canonical = (tasks_dir / CANONICAL_TEST_SH).read_bytes()
    issues = []
    for d in task_dirs(tasks_dir):
        test_sh = d / "tests" / "test.sh"
        if not test_sh.is_file() or test_sh.read_bytes() != canonical:
            issues.append(f"{d.name}: tests/test.sh differe de {CANONICAL_TEST_SH}")
            if not check:
                test_sh.parent.mkdir(exist_ok=True)
                test_sh.write_bytes(canonical)
        if test_sh.is_file() and not test_sh.stat().st_mode & stat.S_IXUSR:
            issues.append(f"{d.name}: tests/test.sh non executable")
            if not check:
                _make_executable(test_sh)
        toml = d / "task.toml"
        text = toml.read_text(encoding="utf-8")
        found = _IMAGE_RE.findall(text)
        if len(found) != 1:
            raise ValueError(f"{toml}: {len(found)} lignes docker_image (attendu : 1)")
        fixed = text
        if found[0] != image:
            issues.append(f"{d.name}: docker_image {found[0]} (attendu : {image})")
            fixed = _IMAGE_RE.sub(f'docker_image = "{image}"', fixed)
        raw = tomllib.loads(text)
        got = raw.get("environment", {}).get("network_mode")
        if got != ENVIRONMENT_NETWORK:
            issues.append(f"{d.name}: [environment] network_mode {got!r} "
                          f"(attendu : {ENVIRONMENT_NETWORK!r})")
            fixed = set_network_mode(fixed, "environment", ENVIRONMENT_NETWORK,
                                     ENVIRONMENT_NETWORK_COMMENT)
        hosts = raw.get("environment", {}).get("allowed_hosts") or []
        unrelayed = sorted(set(hosts) - set(PROXY_RELAY_HOSTS))
        if unrelayed:                                   # a corriger a la main
            issues.append(f"{d.name}: [environment] allowed_hosts hors des index relayes par "
                          f"le mandataire : {', '.join(unrelayed)}")
        verifier_env = raw.get("verifier", {}).get("environment")
        if verifier_env is None:
            issues.append(f"{d.name}: [verifier.environment] absente (verifier sans reseau)")
            fixed = fixed.rstrip("\n") + "\n" + VERIFIER_ENVIRONMENT_BLOCK
        elif verifier_env != VERIFIER_ENVIRONMENT:      # a corriger a la main
            issues.append(f"{d.name}: [verifier.environment] {verifier_env} "
                          f"(attendu : {VERIFIER_ENVIRONMENT})")
        for section in ("agent", "verifier"):           # changement de phase : refuse par Harbor
            if "network_mode" in raw.get(section, {}):
                issues.append(f"{d.name}: [{section}] network_mode a retirer (sandbox statique)")
        if not check and fixed != text:
            toml.write_text(fixed, encoding="utf-8")
    return issues


def new(tasks_dir: Path, task_id: str, *, suite: str = "candidate",
        image: str = DEFAULT_POD_IMAGE) -> Path:
    """Cree `tasks_dir/task_id` depuis bench/task_template/ (hors de tasks/ : Harbor le
    prendrait pour une tache)."""
    if not _ID_RE.fullmatch(task_id):
        raise ValueError(f"id de tache invalide : {task_id!r} (minuscules, chiffres, _)")
    if suite not in SUITES:
        raise ValueError(f"suite inconnue : {suite} ({', '.join(SUITES)})")
    dest = tasks_dir / task_id
    if dest.exists():
        raise FileExistsError(f"{dest} existe deja")
    if not (tasks_dir / CANONICAL_TEST_SH).is_file():
        raise ValueError(f"{tasks_dir / CANONICAL_TEST_SH} absent : --tasks-dir doit designer un "
                         "dossier de taches du banc (tasks/), qui porte le test.sh commun")
    values = {"task_id": task_id, "suite": suite, "image": image}
    for src in sorted(TEMPLATE_DIR.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        target = dest / src.relative_to(TEMPLATE_DIR)
        target.parent.mkdir(parents=True, exist_ok=True)
        if src.name in TEMPLATED:
            # `${nom}` remplaces a l'identique ; le reste (shell, TOML) n'est pas touche
            text = src.read_text(encoding="utf-8")
            for key, value in values.items():
                text = text.replace(f"${{{key}}}", value)
            target.write_text(text, encoding="utf-8")
            shutil.copymode(src, target)
        else:
            shutil.copy2(src, target)
    shutil.copy2(tasks_dir / CANONICAL_TEST_SH, dest / "tests" / "test.sh")
    _make_executable(dest / "tests" / "test.sh")
    return dest
