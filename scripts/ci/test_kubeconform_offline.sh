#!/bin/sh
# Run inside a network namespace without any route: fail-closed cases, then every CI render.
# Usage: sh scripts/ci/test_kubeconform_offline.sh <directory holding the CI renders>
set -eu

renders="${1:?render directory is required}"
here="$(cd "$(dirname "$0")" && pwd)"

# The header line is the whole IPv4 routing table when the network is really disconnected.
if [ "$(wc -l < /proc/net/route)" -gt 1 ]; then
  echo "test_kubeconform_offline.sh: a network route is still present" >&2
  exit 1
fi
echo "ok no network route"

sh "${here}/test_kubeconform.sh"
sh "${here}/kubeconform.sh" "${renders}/dashboard-renders"/*.yaml
sh "${here}/kubeconform.sh" -skip traefik.io/v1alpha1/IngressRoute "${renders}"/rendered*.yaml
