#!/usr/bin/env bash
# Only run-local candidates on disposable hosted CI runners, never a published image.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
case "$2" in
    app) tag=knowledge-vault:ci; variable=KV_CI_APP_IMAGE ;;
    backup) tag=knowledge-vault-backup:ci; variable=KV_CI_BACKUP_IMAGE ;;
    *) exit 2 ;;
esac
directory="$RUNNER_TEMP/ci-fixture-$2"
source=$(/usr/bin/git rev-parse HEAD)
[[ "$source" =~ ^[0-9a-f]{40}$ ]]
identity() {
    docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$tag"
}
case "$1" in
    export)
        mkdir -m 700 "$directory"
        read -r image platform <<< "$(identity)"
        [[ "$image" =~ ^sha256:[0-9a-f]{64}$ && "$platform" == linux/amd64 ]]
        printf '%s\n%s\n' "$source" "$image" > "$directory/identity"
        docker save "$tag" | gzip -1 > "$directory/image.tar.gz"
        (cd "$directory" && sha256sum identity image.tar.gz > SHA256SUMS)
        ;;
    load)
        # Exact candidate source and archive integrity; fail rather than rebuilding.
        (cd "$directory" && sha256sum identity image.tar.gz | cmp - SHA256SUMS)
        mapfile -t record < "$directory/identity"
        [[ "${#record[@]}" == 2 && "${record[0]}" == "$source" ]]
        [[ "${record[1]}" =~ ^sha256:[0-9a-f]{64}$ ]]
        docker load --input "$directory/image.tar.gz"
        [[ "$(identity)" == "${record[1]} linux/amd64" ]]
        printf '%s=%s\n' "$variable" "${record[1]}" >> "$GITHUB_ENV"
        ;;
    *) exit 2 ;;
esac
