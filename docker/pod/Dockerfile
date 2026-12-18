# Image des essais du benchmark (pods agent et verifier du sandbox onyxia-k8s) : l'image Onyxia r-python-julia
# (variante vscode, qui embarque opencode) + Claude Code + les bibliotheques que supposent les
# taches. Construite et publiee par .github/workflows/pod-image.yml sur
# ghcr.io/micedre/onyxia-agent-bench-pod.
#
#   docker build -f docker/pod/Dockerfile -t onyxia-agent-bench-pod docker/pod
#
# Tout le build est fait par les scripts de ce dossier (comme dans InseeFrLab/images-datascience).
# On garde le CMD/EXPOSE de l'image de base : elle reste utilisable comme service VS Code Onyxia ;
# les pods du benchmark remplacent la commande par `sleep`.
ARG BASE_IMAGE=inseefrlab/onyxia-vscode-r-python-julia:r4.6.1-py3.13.15-2026.09.07
FROM ${BASE_IMAGE}

# Repete apres FROM : un ARG d'avant FROM n'est pas visible dans les etapes suivantes.
ARG BASE_IMAGE
ARG CLAUDE_VERSION=2.1.286
# opencode 2.x a la place de celui de l'image de base (1.18.29) ; le tag publie prend le suffixe
# -opencodeX.Y.Z (cf. .github/workflows/pod-image.yml). Le banc n'accepte que la 2.x
# (bench.agents.BenchOpenCode) ; vide : l'opencode de la base, sans suffixe.
ARG OPENCODE_VERSION=2.6.1

LABEL maintainer="micedre" \
      org.opencontainers.image.description="onyxia-agent-bench cell image: Onyxia r-python-julia + opencode + Claude Code + task libraries" \
      org.opencontainers.image.base.name="${BASE_IMAGE}"

USER root

COPY --chmod=0755 install-claude.sh install-opencode.sh write-manifest.sh /opt/
COPY requirements.txt /tmp/requirements.txt

# - claude   : binaire natif, version epinglee, sha256 verifie (/usr/local/bin/claude)
# - opencode : si OPENCODE_VERSION est donnee, binaire npm epingle, sha512 verifie
#              (/usr/local/bin/opencode, a la place de celui de l'image de base)
# - python   : bibliotheques des taches, par-dessus celles de l'image de base
# - R        : testthat et targets (t05, t26) ; renv, devtools, lintr existent deja
RUN /opt/install-claude.sh "${CLAUDE_VERSION}" && \
    if [ -n "${OPENCODE_VERSION}" ]; then /opt/install-opencode.sh "${OPENCODE_VERSION}"; fi && \
    uv pip install --system --no-cache -r /tmp/requirements.txt && \
    install2.r --ncpus -1 --error testthat targets styler && \
    BASE_IMAGE_REF="${BASE_IMAGE}" /opt/write-manifest.sh && \
    # Fix user permissions
    /opt/fix-user-permissions.sh && \
    # Clean
    /opt/clean.sh

# La version installee est epinglee : elle ne doit pas se mettre a jour pendant un run.
ENV DISABLE_AUTOUPDATER=1
ENV OPENCODE_DISABLE_AUTOUPDATE=1

USER 1000
