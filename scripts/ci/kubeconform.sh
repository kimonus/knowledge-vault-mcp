#!/bin/sh
# Strict kubeconform against the committed, checksum-verified schema snapshot. Needs no network.
# Usage: sh scripts/ci/kubeconform.sh [-skip group/version/Kind] <manifest.yaml>...
set -eu

root="$(cd "$(dirname "$0")/schemas/kubernetes" && pwd)"
. "${root}/source.conf"

# Callers choose manifests and explicit skips, never schema sources or leniency.
skip=
if [ "${1:-}" = -skip ]; then
  skip="${2:?-skip requires group/version/Kind}"
  shift 2
fi
test "$#" -gt 0 || { echo "kubeconform.sh: no manifests given" >&2; exit 2; }
for argument in "$@"; do
  case "${argument}" in
    -*) echo "kubeconform.sh: unsupported argument: ${argument}" >&2; exit 2 ;;
  esac
done

# The manifest must describe exactly the files present: a changed, missing or extra file fails.
if ! (cd "${root}" && find . ! -type d ! -name SHA256SUMS | LC_ALL=C sort |
  xargs sha256sum | diff SHA256SUMS -); then
  echo "kubeconform.sh: schema snapshot does not match ${root}/SHA256SUMS" >&2
  exit 1
fi

exec kubeconform -strict -summary -kubernetes-version "${KUBERNETES_VERSION}" \
  -schema-location "${root}/{{.NormalizedKubernetesVersion}}-standalone{{.StrictSuffix}}/{{.ResourceKind}}{{.KindSuffix}}.json" \
  ${skip:+-skip "${skip}"} "$@"
