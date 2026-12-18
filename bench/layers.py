"""Couches de config C0..C4 : chargement de l'echelle et rendu pour chaque agent.

Les couches de `configs/layers/<nom>/` restent la source unique, dans la disposition PROJET
d'opencode-onyxia (`root/AGENTS.md`, `root/.opencode/...`, `root/prompts/...`, et
`opencode.patch.json` fusionne dans opencode.json). Ce module les assemble, puis les rend :

* dans le dossier de config GLOBAL et isole de l'agent (`render_opencode`, `render_claude`) :
  c'est ainsi qu'opencode-onyxia est installe en vrai, et le workspace note ne contient alors
  que les fixtures et le travail de l'agent (docs/harbor-rewrite-plan.md, decision 5) ;

      opencode (XDG_CONFIG_HOME/opencode/)   Claude Code (CLAUDE_CONFIG_DIR/)
        opencode.json                          CLAUDE.md      (AGENTS.md + prompt de `build`)
        AGENTS.md                              skills/<s>/    (meme format SKILL.md)
        skills/<s>/, command/<c>.md            agents/<a>.md  (sous-agents, prompts inlines)
        prompts/                               settings.json  (permissions)

* dans le workspace (disposition projet) pour l'ancien harnais : `configs.materialize` et
  `agents.materialize_claude` (supprimes en phase 7), qui reutilisent les memes fonctions.

Verifie en phase 0 sur l'image des cellules : opencode resout `{file:./prompts/...}` par rapport
a l'opencode.json global et charge AGENTS.md, skills/ et command/ globaux ; Claude Code charge
CLAUDE.md, skills/ et agents/ depuis CLAUDE_CONFIG_DIR avec `--setting-sources user`.

Traduction opencode -> Claude Code (regles d'equite a garder alignees avec le README) :
  * en headless personne ne repond a un `ask` : tout ce qui n'est pas explicitement autorise est
    refuse, comme opencode le fait implicitement (cf. docs/UPSTREAM_FINDINGS.md, rejets de C4).
    `*: ask` disparait donc (plus de `Bash` nu) et les `ask`/`deny` nommes vont en `deny` ;
  * C0 recoit la meme permission large que la config opencode nue : edition et shell autorises,
    web refuse ;
  * `.opencode/command/*` est abandonne (inerte en non interactif, cf. README) ;
  * ne se traduisent pas : modele/temperature/top_p/steps par agent (`model: inherit`), allowlist
    bash propre au sous-agent `reviewer` (reste en lecture seule par son prompt et ses outils).
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import yaml

from bench.core.schema import ConfigSpec

OPENCODE_CONFIG = "opencode.json"
PROJECT_DIR = ".opencode"   # prefixe de la disposition projet, absent du dossier global

# Agents dont le modele n'est jamais ecrase par `model=` : "reviewer" doit rester sur un
# modele different de celui qu'il note (le but est un second avis independant, pas le
# modele qui se note lui-meme) ; "dataviz-vision" est fige sur un modele vision - lui
# imposer le modele texte teste par le run casserait sa seule raison d'etre.
MODEL_OVERRIDE_EXCLUDE_AGENTS = {"reviewer", "dataviz-vision"}

# Fournisseur ad hoc : n'importe quel endpoint OpenAI-compatible, sans declaration prealable.
# `--model custom/<id> --base-url <url>` ; l'URL et la cle viennent de l'environnement (jamais
# ecrites dans opencode.json) et le modele est declare ici, a la volee.
CUSTOM_PROVIDER = "custom"
CUSTOM_BASE_URL_ENV = "OPENCODE_CUSTOM_BASE_URL"
CUSTOM_API_KEY_ENV = "OPENCODE_CUSTOM_API_KEY"

_FILE_REF = re.compile(r"\{file:([^}]+)\}")
_CLAUDE_BASE_ALLOW = ["Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Glob", "Grep",
                      "TodoWrite"]
# Sous-agents en lecture seule (outils restreints cote Claude).
_READONLY_TOOLS = {"reviewer": "Read, Grep, Glob, Bash", "dataviz-vision": "Read"}


# --------------------------------------------------------------------------------------
# Echelle et assemblage
# --------------------------------------------------------------------------------------
def load_ladder(configs_dir: Path) -> tuple[str, dict[str, ConfigSpec]]:
    data = yaml.safe_load((configs_dir / "ladder.yaml").read_text(encoding="utf-8"))
    base = data["base"]
    configs = {cid: ConfigSpec(cid, layers or [])
               for cid, layers in data["configs"].items()}
    return base, configs


def deep_merge(a: dict, b: dict) -> dict:
    """Fusionne b dans a (recursif pour les dicts) et renvoie a."""
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            deep_merge(a[k], v)
        else:
            a[k] = v
    return a


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inject_custom_provider(cfg: dict, model_id: str) -> None:
    cfg.setdefault("provider", {})[CUSTOM_PROVIDER] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Endpoint ad hoc",
        "options": {"baseURL": f"{{env:{CUSTOM_BASE_URL_ENV}}}",
                    "apiKey": f"{{env:{CUSTOM_API_KEY_ENV}}}"},
        "models": {model_id: {}},
    }


def layer_roots(config: ConfigSpec, configs_dir: Path) -> list[Path]:
    return [configs_dir / "layers" / layer / "root" for layer in config.layers]


def merged_patch(config: ConfigSpec, configs_dir: Path) -> dict:
    """Fusion des `opencode.patch.json` des couches, dans l'ordre de l'echelle."""
    patch: dict = {}
    for layer in config.layers:
        p = configs_dir / "layers" / layer / "opencode.patch.json"
        if p.exists():
            deep_merge(patch, json.loads(p.read_text(encoding="utf-8")))
    return patch


def opencode_config(config: ConfigSpec, configs_dir: Path, base: str,
                    model: str | None = None) -> dict:
    """opencode.json : base + patches des couches.

    Si `model` est fourni, ecrase le "model" de premier niveau et celui de chaque agent
    (sauf `MODEL_OVERRIDE_EXCLUDE_AGENTS`) par cette valeur. Necessaire car `--model`/`-m`
    ne s'applique qu'a l'agent primaire invoque par `opencode run` : un agent delegue via
    le tool `task` (python-ds, r-ds, mlops) tourne sinon sur le modele fige dans sa propre
    entree "agent" de la config, quel que soit `--model` - ce qui casse la promesse "meme
    modele sur toute l'echelle" du benchmark des qu'on teste un modele different de celui
    code en dur dans les couches. Constate empiriquement : un agent `r-ds` delegue restait
    sur qwen3-6-35b-moe alors que `--model` demandait qwen3-8-27b pour l'agent `build`."""
    cfg = json.loads((configs_dir / base / OPENCODE_CONFIG).read_text(encoding="utf-8"))
    for layer in config.layers:
        patch = configs_dir / "layers" / layer / "opencode.patch.json"
        if patch.exists():
            deep_merge(cfg, json.loads(patch.read_text(encoding="utf-8")))

    if model and model.startswith(CUSTOM_PROVIDER + "/"):
        inject_custom_provider(cfg, model.partition("/")[2])

    if model:
        if "model" in cfg:
            cfg["model"] = model
        for agent_name, agent_cfg in cfg.get("agent", {}).items():
            if agent_name in MODEL_OVERRIDE_EXCLUDE_AGENTS:
                continue
            if isinstance(agent_cfg, dict) and "model" in agent_cfg:
                agent_cfg["model"] = model
    return cfg


def layer_files(config: ConfigSpec, configs_dir: Path) -> list[tuple[Path, Path]]:
    """[(fichier source, chemin relatif en disposition projet)] des `root/` des couches, dans
    l'ordre de l'echelle (une couche plus haute ecrase un meme chemin)."""
    out: list[tuple[Path, Path]] = []
    for root in layer_roots(config, configs_dir):
        if root.is_dir():
            out += [(p, p.relative_to(root)) for p in sorted(root.rglob("*")) if p.is_file()]
    return out


def global_rel(project_rel: Path) -> Path:
    """Disposition projet -> dossier de config global d'opencode (`.opencode/x` -> `x`)."""
    parts = project_rel.parts
    return Path(*parts[1:]) if parts and parts[0] == PROJECT_DIR else project_rel


def dumps_config(cfg: dict) -> str:
    return json.dumps(cfg, indent=2, ensure_ascii=False)


# --------------------------------------------------------------------------------------
# Claude Code
# --------------------------------------------------------------------------------------
def resolve_prompt(template: str, roots: list[Path]) -> str:
    """Remplace chaque `{file:./chemin}` par le contenu du fichier trouve dans une couche."""
    def sub(m: re.Match) -> str:
        rel = m.group(1).strip().removeprefix("./")
        for root in roots:
            f = root / rel
            if f.is_file():
                return f.read_text(encoding="utf-8").strip()
        raise FileNotFoundError(f"prompt {rel!r} introuvable dans les couches {roots}")
    return _FILE_REF.sub(sub, template)


def bash_rules(bash: dict) -> tuple[list[str], list[str], bool]:
    """(allow, deny, wildcard_allow) depuis la table `permission.bash` d'opencode."""
    allow: list[str] = []
    deny: list[str] = []
    wildcard_allow = False
    for pattern, action in bash.items():
        if pattern == "*":
            wildcard_allow = action == "allow"
        elif action == "allow":
            allow.append(f"Bash({pattern})")
        else:  # ask | deny : refuse en headless
            deny.append(f"Bash({pattern})")
    return allow, deny, wildcard_allow


def _frontmatter_value(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # une chaine JSON est du YAML valide


def claude_files(config: ConfigSpec, configs_dir: Path) -> dict[str, str | Path]:
    """Traduction des couches pour Claude Code, en disposition de CLAUDE_CONFIG_DIR :
    {chemin relatif: texte, ou fichier source a copier tel quel (skills)}. Vide a C0 sauf
    settings.json."""
    roots = layer_roots(config, configs_dir)
    patch = merged_patch(config, configs_dir)
    files: dict[str, str | Path] = {}

    claude_md: list[str] = []
    has_skills = False
    for root in roots:
        if not root.is_dir():
            continue
        agents_md = root / "AGENTS.md"
        if agents_md.is_file():
            claude_md.append(agents_md.read_text(encoding="utf-8").strip())
        skills = root / PROJECT_DIR / "skills"
        if skills.is_dir():
            has_skills = True
            for src in sorted(skills.rglob("*")):
                if src.is_file():
                    files[(Path("skills") / src.relative_to(skills)).as_posix()] = src

    agents = patch.get("agent", {})
    # Prompt de l'agent primaire `build` (base + build + contrat de fin) : opencode le charge
    # comme prompt systeme ; Claude Code n'a pas d'agent primaire configurable -> CLAUDE.md.
    build = agents.get("build")
    if build and build.get("prompt"):
        claude_md.append(resolve_prompt(build["prompt"], roots))
    if claude_md:
        files["CLAUDE.md"] = "\n\n".join(claude_md) + "\n"

    has_subagents = False
    for name, spec in agents.items():
        if spec.get("mode") != "subagent":
            continue
        has_subagents = True
        fm = ["---", f"name: {name}",
              f"description: {_frontmatter_value(spec.get('description', name))}",
              "model: inherit"]
        if name in _READONLY_TOOLS:
            fm.append(f"tools: {_READONLY_TOOLS[name]}")
        fm.append("---")
        files[f"agents/{name}.md"] = ("\n".join(fm) + "\n\n"
                                      + resolve_prompt(spec["prompt"], roots) + "\n")

    perm = patch.get("permission", {})
    allow = list(_CLAUDE_BASE_ALLOW)
    deny: list[str] = []
    bash = perm.get("bash")
    if isinstance(bash, dict):
        b_allow, b_deny, wildcard = bash_rules(bash)
        allow += (["Bash"] if wildcard else []) + b_allow
        deny += b_deny
    else:
        # config nue : meme permission que l'opencode.json de base (`bash: allow`)
        allow.append("Bash")
    # web : refuse dans la config nue ; `ask` (guardrails) vaut refus en headless
    deny += ["WebFetch", "WebSearch"]
    if has_skills:
        allow.append("Skill")
    if has_subagents:
        allow.append("Task")
    files["settings.json"] = json.dumps({"permissions": {"allow": allow, "deny": deny}},
                                        indent=2, ensure_ascii=False)
    return files


# --------------------------------------------------------------------------------------
# Rendu dans le dossier de config global
# --------------------------------------------------------------------------------------
def _put(dest: Path, rel: str | Path, content: str | Path) -> str:
    target = dest / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, Path):
        shutil.copy2(content, target)
    else:
        target.write_text(content, encoding="utf-8")
    return sha256_file(target)


def render_opencode(config: ConfigSpec, configs_dir: Path, base: str, dest: Path,
                    model: str | None = None) -> dict[str, str]:
    """Ecrit la config opencode de `config` dans `dest` (= `$XDG_CONFIG_HOME/opencode`).
    Renvoie {chemin relatif: sha256} des fichiers ecrits (voir `tree_digest`)."""
    written: dict[str, str] = {}
    for src, rel in layer_files(config, configs_dir):
        g = global_rel(rel).as_posix()
        written[g] = _put(dest, g, src)
    written[OPENCODE_CONFIG] = _put(dest, OPENCODE_CONFIG,
                                    dumps_config(opencode_config(config, configs_dir, base, model)))
    return dict(sorted(written.items()))


def render_claude(config: ConfigSpec, configs_dir: Path, dest: Path) -> dict[str, str]:
    """Ecrit la config Claude Code de `config` dans `dest` (= `CLAUDE_CONFIG_DIR`).
    Renvoie {chemin relatif: sha256} des fichiers ecrits."""
    return dict(sorted((rel, _put(dest, rel, content))
                       for rel, content in claude_files(config, configs_dir).items()))


def tree_digest(files: dict[str, str]) -> str:
    """Empreinte d'une config rendue ({chemin: sha256}) : identifie exactement ce que l'agent
    a recu, pour les metadonnees du run."""
    h = hashlib.sha256()
    for rel, digest in sorted(files.items()):
        h.update(f"{rel}\0{digest}\n".encode())
    return h.hexdigest()
