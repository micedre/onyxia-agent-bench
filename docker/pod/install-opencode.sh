#!/bin/bash
# Installe opencode 2.x (binaire linux-x64 publie sur npm : @opencode/cli-linux-x64) dans
# ${INSTALL_DIR:-/usr/local/bin}, a une version DONNEE, apres verification de l'empreinte sha512
# que publie le registre npm (dist.integrity) - sans installeur `curl | bash` ni mise a jour.
# Remplace l'opencode de l'image de base (1.18.29 dans r4.6.1-py3.13.15-2026.09.07) : cette
# version grossit de 20 a 60 MiB/s tant que le modele n'a pas fini de repondre, d'ou des agents
# tues (OOMKilled) - cf. docs/harbor-rebaseline-report.md, « Fiabilite ».
#
#   install-opencode.sh <X.Y.Z>
#
# NPM_REGISTRY permet un miroir interne.
set -euo pipefail

VERSION="${1:?usage: install-opencode.sh <X.Y.Z>}"
REGISTRY="${NPM_REGISTRY:-https://registry.npmjs.org}"
PKG="@opencode/cli-linux-x64"
INSTALL_DIR="${INSTALL_DIR:-/usr/local/bin}"

if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "version d'opencode invalide : '${VERSION}'" >&2
    exit 1
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

META="$(curl -fsSL "${REGISTRY}/${PKG}/${VERSION}")"
TARBALL="$(jq -er '.dist.tarball' <<<"${META}")"
INTEGRITY="$(jq -er '.dist.integrity' <<<"${META}")"
if [[ ! "$INTEGRITY" =~ ^sha512-[A-Za-z0-9+/]+=*$ ]]; then
    echo "empreinte illisible pour ${PKG}@${VERSION} : '${INTEGRITY}'" >&2
    exit 1
fi
if [[ "$TARBALL" != "${REGISTRY}/"* ]]; then
    echo "archive hors du registre : '${TARBALL}'" >&2
    exit 1
fi

curl -fsSL "${TARBALL}" -o "${TMP_DIR}/pkg.tgz"
SHA512="$(printf '%s' "${INTEGRITY#sha512-}" | base64 -d | od -An -vtx1 | tr -d ' \n')"
echo "${SHA512}  ${TMP_DIR}/pkg.tgz" | sha512sum --check --strict

tar -xzf "${TMP_DIR}/pkg.tgz" -C "${TMP_DIR}" package/bin/opencode
mkdir -p "${INSTALL_DIR}"
install -m 0755 "${TMP_DIR}/package/bin/opencode" "${INSTALL_DIR}/opencode"

# L'image de base a son propre opencode : c'est celui-ci qui doit etre trouve dans le PATH.
FOUND="$(command -v opencode)"
if [[ "$FOUND" != "${INSTALL_DIR}/opencode" ]]; then
    echo "opencode resolu en '${FOUND}', pas en ${INSTALL_DIR}/opencode" >&2
    exit 1
fi
REPORTED="$(HOME="${TMP_DIR}" XDG_DATA_HOME="${TMP_DIR}" XDG_CONFIG_HOME="${TMP_DIR}" \
    XDG_CACHE_HOME="${TMP_DIR}" XDG_STATE_HOME="${TMP_DIR}" OPENCODE_DISABLE_AUTOUPDATE=1 \
    "${INSTALL_DIR}/opencode" --version 2>&1 | tail -n 1)"
if [[ "$REPORTED" != *"${VERSION}" ]]; then
    echo "opencode --version donne '${REPORTED}', pas ${VERSION}" >&2
    exit 1
fi
echo "opencode ${VERSION} installe dans ${INSTALL_DIR}/opencode (${INTEGRITY})"
