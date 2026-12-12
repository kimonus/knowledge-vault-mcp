#!/usr/bin/env bash
# Test bundle identity checks without registry access or signing credentials.
set -euo pipefail
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export GITHUB_SHA=1111111111111111111111111111111111111111
export GITHUB_REPOSITORY=kimonus/knowledge-vault-mcp
for kind in app backup dashboard; do
  suffix=
  if [[ "$kind" != app ]]; then suffix="-$kind"; fi
  mkdir -p "$tmp/input/delivery-$kind"
  jq -n --arg image "ghcr.io/$GITHUB_REPOSITORY$suffix" --arg commit "$GITHUB_SHA" \
    '{image:$image,commit:$commit,digest:"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}' \
    > "$tmp/input/delivery-$kind/image.json"
done
# Stub external commands; the real packaged chart is validated in the delivery job.
mkdir "$tmp/bin"
cat > "$tmp/bin/helm" <<'STUB'
#!/usr/bin/env bash
set -eu
if [[ "$1" == package ]]; then touch "$4/knowledge-vault-test.tgz"; fi
STUB
printf '#!/bin/sh\nexit 0\n' > "$tmp/bin/kubeconform"
printf '#!/bin/sh\nexit 0\n' > "$tmp/bin/cosign"
chmod +x "$tmp/bin/"*
export PATH="$tmp/bin:$PATH"
bash scripts/ci/delivery_bundle.sh "$tmp/input" "$tmp/good"
jq -e '.image.digest == .backupImage.digest and .image.digest == .dashboard.image.digest and .image.tag == "" and .backupImage.repository == "ghcr.io/kimonus/knowledge-vault-mcp-backup"' "$tmp/good/images.yaml"
(cd "$tmp/good" && sha256sum -c SHA256SUMS)
record="$tmp/input/delivery-backup/image.json"
cp "$record" "$tmp/original"
for mutation in '.commit="wrong"' '.image="wrong"' '.digest="latest"' '.digest=null'; do
  jq "$mutation" "$tmp/original" > "$record"
  if bash scripts/ci/delivery_bundle.sh "$tmp/input" "$tmp/bad"; then
    echo "Accepted invalid identity: $mutation" >&2
    exit 1
  fi
done
rm "$record"
if bash scripts/ci/delivery_bundle.sh "$tmp/input" "$tmp/missing"; then
  echo "Accepted missing image record" >&2
  exit 1
fi
