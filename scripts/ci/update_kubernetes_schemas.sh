#!/bin/sh
# Rebuild the schema snapshot described by schemas/kubernetes/source.conf. Needs network access.
# This is a maintainer action; CI never runs it. Review the resulting diff before committing.
set -eu

root="$(cd "$(dirname "$0")/schemas/kubernetes" && pwd)"
. "${root}/source.conf"
printf '%s\n' "${UPSTREAM_COMMIT}" | grep -Eqx '[0-9a-f]{40}' ||
  { echo "UPSTREAM_COMMIT must be a full commit SHA" >&2; exit 1; }

base="https://raw.githubusercontent.com/yannh/kubernetes-json-schema/${UPSTREAM_COMMIT}"
directory="v${KUBERNETES_VERSION}-standalone-strict"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT INT TERM

mkdir "${work}/${directory}"
curl --fail --silent --show-error --location "${base}/LICENSE" --output "${work}/LICENSE"
for schema in ${SCHEMAS}; do
  curl --fail --silent --show-error --location "${base}/${directory}/${schema}.json" \
    --output "${work}/${directory}/${schema}.json"
done

# Replace the old snapshot only after every download succeeded.
rm -rf "${root}"/v*-standalone-strict
cp -R "${work}/${directory}" "${work}/LICENSE" "${root}/"
(cd "${root}" && find . ! -type d ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)
echo "Snapshot rebuilt in ${root}"
