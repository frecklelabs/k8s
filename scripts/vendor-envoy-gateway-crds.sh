#!/usr/bin/env bash
# Vendor the Envoy Gateway CRDs from the gateway-helm chart into
# kubernetes/apps/networking/envoy-gateway/crds/. The HelmRelease installs the
# chart with `crds: Skip`, so these are the CRDs the clusters run.
#
# To re-vendor:             ./scripts/vendor-envoy-gateway-crds.sh
# To check without writing: ./scripts/vendor-envoy-gateway-crds.sh --check
#
# The check compares every file byte for byte, so a reviewer need not read the
# generated YAML. Requires: helm.

set -euo pipefail

# Bump together with the chart tag in
# kubernetes/apps/networking/envoy-gateway/controller/ocirepository.yaml,
# CRDs first.
TAG=v1.10.1
CHART=oci://mirror.gcr.io/envoyproxy/gateway-helm

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="${SCRIPT_DIR}/../kubernetes/apps/networking/envoy-gateway/crds"

MODE=${1:-vendor}
case "${MODE}" in
  vendor|--check) ;;
  *)
    echo "ERROR: unknown argument '${MODE}'. Use --check or no args." >&2
    exit 64 ;;
esac

command -v helm >/dev/null || { echo "ERROR: helm required" >&2; exit 2; }

WORK=$(mktemp -d)
trap 'rm -rf "${WORK}"' EXIT

helm pull "${CHART}" --version "${TAG}" --untar --untardir "${WORK}" >/dev/null
SRC="${WORK}/gateway-helm/charts/crds/crds/generated"

if [[ "${MODE}" == "--check" ]]; then
  fail=0
  for f in "${SRC}"/*.yaml; do
    name=$(basename "${f}")
    cmp -s "${f}" "${DEST}/${name}" || { echo "MISMATCH: ${name}"; fail=1; }
  done
  # A CRD the chart no longer ships must not stay behind.
  for f in "${DEST}"/gateway.envoyproxy.io_*.yaml; do
    name=$(basename "${f}")
    [[ -f "${SRC}/${name}" ]] || { echo "EXTRA: ${name}"; fail=1; }
  done
  if [[ ${fail} -eq 0 ]]; then
    echo "OK: vendored Envoy Gateway CRDs match ${CHART}:${TAG}"
  fi
  exit ${fail}
fi

cp "${SRC}"/*.yaml "${DEST}/"
echo "Vendored ${CHART}:${TAG}. Check crds/kustomization.yaml lists every file."
