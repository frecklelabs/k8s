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

# Bump TAG and DIGEST with the chart tag in
# kubernetes/apps/networking/envoy-gateway/controller/ocirepository.yaml,
# CRDs first.
TAG=v1.10.1
# The chart digest for TAG, so a re-pushed tag cannot change the reference.
DIGEST=sha256:5f9c690878489c3560d841a73a9d1228ed6616bbb4e40844aee9a853e0fdee9a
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

helm pull "${CHART}@${DIGEST}" --untar --untardir "${WORK}" >/dev/null
SRC="${WORK}/gateway-helm/charts/crds/crds/generated"

# The pull goes by digest, so make sure it is the chart TAG names.
grep -qx "version: ${TAG}" "${WORK}/gateway-helm/Chart.yaml" ||
  { echo "ERROR: ${DIGEST} is not chart ${TAG}" >&2; exit 1; }

if [[ "${MODE}" == "--check" ]]; then
  fail=0
  for f in "${SRC}"/*.yaml; do
    name=$(basename "${f}")
    cmp -s "${f}" "${DEST}/${name}" || { echo "MISMATCH: ${name}"; fail=1; }
    # A file kustomization.yaml does not list is never applied.
    grep -qxF "  - ./${name}" "${DEST}/kustomization.yaml" || { echo "UNLISTED: ${name}"; fail=1; }
  done
  # A CRD the chart no longer ships must not stay behind.
  for f in "${DEST}"/gateway.envoyproxy.io_*.yaml; do
    name=$(basename "${f}")
    [[ -f "${SRC}/${name}" ]] || { echo "EXTRA: ${name}"; fail=1; }
  done
  if [[ ${fail} -eq 0 ]]; then
    echo "OK: vendored Envoy Gateway CRDs match ${CHART}:${TAG}@${DIGEST}"
  fi
  exit ${fail}
fi

cp "${SRC}"/*.yaml "${DEST}/"
echo "Vendored ${CHART}:${TAG}. Check crds/kustomization.yaml lists every file."
