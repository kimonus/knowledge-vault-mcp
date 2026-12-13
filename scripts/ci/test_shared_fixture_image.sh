#!/usr/bin/env bash
# No daemon operations: fake Docker exercises the exact production CI shell contract.
set -euo pipefail
root=$(/usr/bin/git rev-parse --show-toplevel)
temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
export GITHUB_ACTIONS=true RUNNER_ENVIRONMENT=github-hosted
export RUNNER_TEMP="$temporary/runner" GITHUB_ENV="$temporary/env"
export MOCK_LOAD_LOG="$temporary/load-log"
export MOCK_IMAGE="sha256:$(printf 'a%.0s' {1..64})"
mkdir -p "$RUNNER_TEMP" "$temporary/bin"
cat > "$temporary/bin/docker" <<'DOCKER'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
    image) [[ "$2" == inspect ]]; printf '%s linux/amd64\n' "$MOCK_IMAGE" ;;
    save) printf 'synthetic image archive' ;;
    load) [[ "$2" == --input ]]; gzip -t "$3"; printf 'loaded\n' >> "$MOCK_LOAD_LOG" ;;
    *) exit 2 ;;
esac
DOCKER
chmod 700 "$temporary/bin/docker"
export PATH="$temporary/bin:$PATH"
fixture() {
    bash "$root/scripts/ci/shared_fixture_image.sh" "$@"
}
for kind in app backup; do
    fixture export "$kind"
    fixture load "$kind"
done
grep -Fx "KV_CI_APP_IMAGE=$MOCK_IMAGE" "$GITHUB_ENV"
grep -Fx "KV_CI_BACKUP_IMAGE=$MOCK_IMAGE" "$GITHUB_ENV"
[[ "$(wc -l < "$MOCK_LOAD_LOG")" == 2 ]]
directory="$RUNNER_TEMP/ci-fixture-app"
printf 'tampered' >> "$directory/image.tar.gz"
if fixture load app; then echo 'Tampered archive was accepted' >&2; exit 1; fi
[[ "$(wc -l < "$MOCK_LOAD_LOG")" == 2 ]]
# A syntactically valid but different Git source must fail before loading.
printf '%s\n%s\n' "$(printf 'b%.0s' {1..64})" "$MOCK_IMAGE" > "$directory/identity"
(cd "$directory" && sha256sum identity image.tar.gz > SHA256SUMS)
if fixture load app; then echo 'Wrong source was accepted' >&2; exit 1; fi
[[ "$(wc -l < "$MOCK_LOAD_LOG")" == 2 ]]
export MOCK_IMAGE="sha256:$(printf 'c%.0s' {1..64})"
if fixture load backup; then echo 'Wrong loaded image ID was accepted' >&2; exit 1; fi
[[ "$(wc -l < "$GITHUB_ENV")" == 2 ]]
if GITHUB_ACTIONS=false fixture load backup; then
    echo 'Non-hosted invocation was accepted' >&2
    exit 1
fi
echo 'Shared fixture integrity contract passed.'
