#!/usr/bin/env bash
set -euo pipefail
input=${1:?input directory}
out=${2:?output directory}
: "${GITHUB_SHA:?}" "${GITHUB_REPOSITORY:?}"
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]
mkdir -p "$out"
for kind in app backup dashboard; do
  suffix=
  if [[ "$kind" != app ]]; then suffix="-$kind"; fi
  record="$input/delivery-$kind/image.json"
  jq -e --arg commit "$GITHUB_SHA" --arg image "ghcr.io/$GITHUB_REPOSITORY$suffix" \
    '.commit == $commit and .image == $image and (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$"))' "$record" >/dev/null
  mkdir -p "$out/$kind"
  cp "$input/delivery-$kind/"*.json "$out/$kind/"
done
# JSON is valid YAML; pin all three images and clear legacy tags.
jq -n --slurpfile app "$out/app/image.json" --slurpfile backup "$out/backup/image.json" \
  --slurpfile dash "$out/dashboard/image.json" \
  'def pin: {repository:.image,digest:.digest,tag:""};
   {image:($app[0]|pin),backupImage:($backup[0]|pin),dashboard:{image:($dash[0]|pin)}}' > "$out/images.yaml"
helm package charts/knowledge-vault --destination "$out"
# Validate the actual package, not merely the working-tree chart.
chart=("$out"/knowledge-vault-*.tgz)
[[ "${#chart[@]}" == 1 && -f "${chart[0]}" ]]
helm lint "${chart[0]}" -f charts/knowledge-vault/values-minikube.yaml -f "$out/images.yaml"
helm template knowledge-vault "${chart[0]}" -f charts/knowledge-vault/values-minikube.yaml \
  -f "$out/images.yaml" > "$out/rendered-test.yaml"
kubeconform -strict -summary -kubernetes-version 1.33.0 "$out/rendered-test.yaml"
rm "$out/rendered-test.yaml"
printf '%s\n' "$GITHUB_SHA" > "$out/COMMIT"
(
  cd "$out"
  sha256sum COMMIT images.yaml ./*.tgz */*.json > SHA256SUMS
  cosign sign-blob --yes --bundle SHA256SUMS.sigstore.json SHA256SUMS
)
