#!/bin/sh
# Prove that scripts/ci/kubeconform.sh accepts a valid manifest and fails closed otherwise.
# Works on copies of the wrapper and snapshot; needs kubeconform on PATH and no network.
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT INT TERM

printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: fixture\ndata:\n  key: value\n' \
  > "${work}/valid.yaml"
printf 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: fixture\nunknownField: 1\n' \
  > "${work}/invalid.yaml"
printf 'apiVersion: v1\nkind: Secret\nmetadata:\n  name: fixture\n' > "${work}/unbundled.yaml"

fresh() {
  rm -rf "${work}/ci"
  mkdir -p "${work}/ci/schemas"
  cp "${here}/kubeconform.sh" "${work}/ci/"
  cp -R "${here}/schemas/kubernetes" "${work}/ci/schemas/"
  snapshot="${work}/ci/schemas/kubernetes"
  . "${snapshot}/source.conf"
  schemas="${snapshot}/v${KUBERNETES_VERSION}-standalone-strict"
}

reseal() {
  (cd "${snapshot}" && find . ! -type d ! -name SHA256SUMS | LC_ALL=C sort |
    xargs sha256sum > SHA256SUMS)
}

# expect <exit status> <required output> <case name> <arguments>...
expect() {
  wanted="$1"
  message="$2"
  name="$3"
  shift 3
  status=0
  sh "${work}/ci/kubeconform.sh" "$@" > "${work}/output" 2>&1 || status=$?
  if [ "${status}" != "${wanted}" ] || ! grep -q -- "${message}" "${work}/output"; then
    echo "FAIL ${name}: exit ${status}, expected ${wanted} with '${message}'" >&2
    cat "${work}/output" >&2
    exit 1
  fi
  echo "ok ${name} (exit ${status})"
}

mismatch='schema snapshot does not match'

fresh
expect 0 'Valid: 1, Invalid: 0, Errors: 0' 'valid manifest' "${work}/valid.yaml"
expect 1 'additional properties' 'invalid manifest' "${work}/invalid.yaml"
expect 1 'could not find schema' 'kind without a bundled schema' "${work}/unbundled.yaml"
expect 2 'unsupported argument' 'leniency flag' -ignore-missing-schemas "${work}/valid.yaml"
expect 2 'no manifests given' 'no manifests'

rm "${schemas}/configmap-v1.json"
expect 1 "${mismatch}" 'deleted schema' "${work}/valid.yaml"
reseal
expect 1 'could not find schema' 'absent schema, resealed' "${work}/valid.yaml"

# An empty schema accepts anything, so only the checksum prevents a false success.
fresh
echo '{}' > "${schemas}/configmap-v1.json"
expect 1 "${mismatch}" 'permissive replacement' "${work}/invalid.yaml"

fresh
cp "${schemas}/service-v1.json" "${schemas}/configmap-v1.json"
expect 1 "${mismatch}" 'incompatible replacement' "${work}/valid.yaml"

fresh
printf '{"type":' > "${schemas}/configmap-v1.json"
expect 1 "${mismatch}" 'truncated schema' "${work}/valid.yaml"
reseal
expect 1 'Errors: 1' 'truncated schema, resealed' "${work}/valid.yaml"

fresh
echo '{}' > "${schemas}/secret-v1.json"
expect 1 "${mismatch}" 'unlisted extra file' "${work}/unbundled.yaml"

fresh
rm "${snapshot}/SHA256SUMS"
expect 1 "${mismatch}" 'missing checksum manifest' "${work}/valid.yaml"
