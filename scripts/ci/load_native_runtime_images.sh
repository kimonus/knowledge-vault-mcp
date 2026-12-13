#!/usr/bin/env bash
# Exact OCI child import on a disposable native hosted runner only.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
case "$1" in
  docker) engine=(docker) ;;
  podman) engine=(podman --remote=false) ;;
  *) exit 2 ;;
esac
[[ "$TARGET_ARCH" == amd64 || "$TARGET_ARCH" == arm64 ]]
root="$RUNNER_TEMP/release-native"
for kind in app backup; do
  directory="$root/$kind"
  python3 -m scripts.ci.native_backup_archive "$directory/$kind-$TARGET_ARCH.tar" \
    "$TARGET_ARCH" "$root/$kind-load.tar" "$root/$kind-import.json" --kind "$kind"
  expected=$(python3 -m scripts.ci.native_runtime_evidence verify-import "$kind")
  [[ "$expected" =~ ^sha256:[a-f0-9]{64}$ ]]
  # Inventory must succeed; refuse to claim ownership of any pre-existing image.
  known=$("${engine[@]}" image ls --quiet --no-trunc)
  if grep -Fxq "$expected" <<< "$known" || grep -Fxq "${expected#sha256:}" <<< "$known"; then
    echo 'Refusing pre-existing candidate image' >&2
    exit 1
  fi
  "${engine[@]}" load --input "$root/$kind-load.tar"
  if [[ "$kind" == app ]]; then tag="$2"; else tag="$3"; fi
  "${engine[@]}" tag "${expected#sha256:}" "$tag"
  actual=$("${engine[@]}" image inspect --format '{{.Id}}' "$tag")
  [[ "sha256:${actual#sha256:}" == "$expected" ]]
  rm -- "$root/$kind-load.tar"
done
