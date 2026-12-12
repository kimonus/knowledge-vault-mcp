#!/usr/bin/env bash
# Publish only digest-addressed candidates; deployment references are emitted after verification.
set -euo pipefail
: "${IMAGE:?}" "${DIGEST:?}" "${KIND:?}" "${GITHUB_SHA:?}" "${RUNNER_TEMP:?}"
[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]
ref="$IMAGE@$DIGEST"
out="$RUNNER_TEMP/delivery"
mkdir -p "$out"
docker pull --platform linux/amd64 "$ref"
trivy image --exit-code 1 --ignore-unfixed --severity HIGH,CRITICAL "$ref"
case "$KIND" in
  app) syft "$ref" -o "cyclonedx-json=$out/app.sbom.json" ;;
  backup)
    sh scripts/ci/test_backup_restore.sh "$ref"
    syft "$ref" -o "cyclonedx-json=$out/backup.sbom.json" ;;
  dashboard)
    sh scripts/ci/test_dashboard_image.sh "$ref"
    sh scripts/ci/dashboard_sbom.sh "$ref" "$out"
    trivy sbom --exit-code 1 --ignore-unfixed --severity HIGH,CRITICAL "$out/frontend.sbom.cdx.json" ;;
  *) exit 1 ;;
esac
cosign sign --yes "$ref"
for inventory in "$out"/*.json; do
  cosign attest --yes --type cyclonedx --predicate "$inventory" "$ref"
done
cosign verify --certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/ci.yml@refs/heads/main" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com "$ref" > /dev/null
cosign verify-attestation --type cyclonedx --certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/ci.yml@refs/heads/main" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com "$ref" > /dev/null
# Digest references are authoritative. No mutable aliases are created.
jq -n --arg image "$IMAGE" --arg digest "$DIGEST" --arg commit "$GITHUB_SHA" \
  '{image:$image,digest:$digest,commit:$commit}' > "$out/image.json"
