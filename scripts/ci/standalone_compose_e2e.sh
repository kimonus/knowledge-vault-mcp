#!/bin/sh
# Only run in a disposable GitHub-hosted runner; fixture data is left for runner disposal.
set -eu
if [ "${GITHUB_ACTIONS:-}" != true ] || [ "${RUNNER_ENVIRONMENT:-}" != github-hosted ]; then
    echo 'This test requires a disposable GitHub-hosted runner.' >&2
    exit 2
fi
root=$(git rev-parse --show-toplevel)
tmp=$(mktemp -d "${RUNNER_TEMP:?}/kv-compose-e2e.XXXXXXXX")
project="kvci${GITHUB_RUN_ID:?}${GITHUB_RUN_ATTEMPT:?}$$"
export KV_SECRETS_DIR="$tmp/secrets" KV_TEST_SECRETS_DIR="$tmp/secrets"
export KV_APP_IMAGE="kv-compose-ci:${GITHUB_RUN_ID}"
# CI candidate only: publisher index with amd64/arm64; runtime verification is required.
export KV_GATEWAY_IMAGE='ghcr.io/nginxinc/nginx-unprivileged@sha256:8ff43bb0bd15a960d4cce6bcdfabf97c6aeb29067e3ec401f5d0eb77e66d4f8c'
compose() {
    if [ "${KV_TEST_FULL_PROFILE:-}" = 1 ]; then
        docker compose -p "$project" -f "$root/deploy/standalone/compose.yaml" -f "$root/deploy/standalone/compose.full.yaml" "$@"
    else
        docker compose -p "$project" -f "$root/deploy/standalone/compose.yaml" "$@"
    fi
}
wait_gateway() {
    attempt=0
    until curl --noproxy '*' -4 --silent --show-error --cacert "$KV_SECRETS_DIR/tls-cert.pem" \
        --output /dev/null https://localhost:8443/ 2>/dev/null; do
        attempt=$((attempt + 1))
        if [ "$attempt" -ge 30 ]; then
            echo 'TLS gateway did not become reachable; diagnostic TLS request follows.' >&2
            curl --noproxy '*' -4 --silent --show-error --cacert "$KV_SECRETS_DIR/tls-cert.pem" \
                --output /dev/null https://localhost:8443/ || :
            curl --silent --show-error --cacert "$KV_SECRETS_DIR/tls-cert.pem" \
                --output /dev/null https://127.0.0.1:8443/ || :
            gateway=$(compose ps -q gateway)
            if [ -n "$gateway" ]; then
                docker inspect --format 'gateway state={{.State.Status}} exit={{.State.ExitCode}} restarts={{.RestartCount}}' "$gateway" || :
                docker inspect --format 'ports={{json .NetworkSettings.Ports}} command={{.Path}} {{json .Args}}' "$gateway" || :
                docker port "$gateway" || :
                docker exec "$gateway" cat /proc/net/tcp || :
                docker logs "$gateway" || :
            fi
            ss -ltn '( sport = :8443 )' || :
            exit 1
        fi
        sleep 2
    done
}
chmod 755 "$tmp"
if [ "${KV_TEST_PRIVATE_SECRETS:-}" = 1 ]; then
python3 "$root/deploy/standalone/provision-secrets.py" "$KV_SECRETS_DIR"
python3 - <<'PY'
import hashlib, hmac, json, os, secrets
from pathlib import Path
p = Path(os.environ['KV_SECRETS_DIR'])
writer = (p / 'device-token').read_text()
reader = 'kv_' + secrets.token_urlsafe(32)
(p / 'writer-token').write_text(writer)
(p / 'reader-token').write_text(reader)
records = json.loads((p / 'bootstrap-tokens').read_text())
records.append({'principal_id': 'reader', 'sha256': hmac.new((p / 'token-pepper').read_bytes(), reader.encode(), hashlib.sha256).hexdigest(), 'scopes': ['knowledge:read']})
(p / 'bootstrap-tokens').write_text(json.dumps(records))
PY
else
mkdir -m 755 "$KV_SECRETS_DIR"
python3 - <<'PY'
import hashlib
import hmac
import json
import os
from pathlib import Path

root = Path(os.environ['KV_SECRETS_DIR'])
pepper = 'ci-fixture-pepper-not-a-real-secret'
tokens = {'writer': ('ci-fixture-writer-token', ['knowledge:read', 'knowledge:write']),
          'reader': ('ci-fixture-reader-token', ['knowledge:read'])}
records = []
for name, (token, scopes) in tokens.items():
    (root / f'{name}-token').write_text(token)
    records.append({'principal_id': name, 'sha256': hmac.new(
        pepper.encode(), token.encode(), hashlib.sha256).hexdigest(), 'scopes': scopes})
(root / 'token-pepper').write_text(pepper)
(root / 'bootstrap-tokens').write_text(json.dumps(records))
(root / 'postgres-password').write_text('ci-fixture-database-password')
(root / 'database-url').write_text(
    'postgresql://knowledge_vault:ci-fixture-database-password@db:5432/knowledge_vault')
PY
fi
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
    -keyout "$KV_SECRETS_DIR/tls-key.pem" -out "$KV_SECRETS_DIR/tls-cert.pem" >/dev/null 2>&1
# These are throwaway fixture credentials on an isolated disposable runner only.
if [ "${KV_TEST_PRIVATE_SECRETS:-}" = 1 ]; then
    # Only newly generated disposable CI files: no production paths or recursive ownership changes.
    chmod 711 "$KV_SECRETS_DIR"
    chmod 600 "$KV_SECRETS_DIR"/database-url "$KV_SECRETS_DIR"/token-pepper "$KV_SECRETS_DIR"/bootstrap-tokens "$KV_SECRETS_DIR"/postgres-password "$KV_SECRETS_DIR"/tls-key.pem "$KV_SECRETS_DIR"/writer-token "$KV_SECRETS_DIR"/reader-token
    chmod 644 "$KV_SECRETS_DIR/tls-cert.pem"
    sudo chown 10001:10001 "$KV_SECRETS_DIR"/database-url "$KV_SECRETS_DIR"/token-pepper "$KV_SECRETS_DIR"/bootstrap-tokens
    sudo chown 999:999 "$KV_SECRETS_DIR/postgres-password"
    sudo chown 101:101 "$KV_SECRETS_DIR/tls-key.pem"
else
    chmod 644 "$KV_SECRETS_DIR"/*
fi
if [ "${KV_CI_REQUIRE_SHARED_IMAGES:-false}" = true ]; then
    KV_APP_IMAGE="${KV_CI_APP_IMAGE:?shared app candidate missing}"
    docker image inspect "$KV_APP_IMAGE" >/dev/null
else
    docker build --pull=false -t "$KV_APP_IMAGE" "$root"
fi
KV_APP_IMAGE=$(docker image inspect --format '{{.Id}}' "$KV_APP_IMAGE")
export KV_APP_IMAGE
if [ "${KV_TEST_FULL_PROFILE:-}" = 1 ]; then
    mkdir "$tmp/synthetic-model"
    chmod 777 "$tmp/synthetic-model" # Synthetic fixture on the disposable runner only.
    docker run --network none --read-only --tmpfs /tmp:mode=1777 --cap-drop ALL --security-opt no-new-privileges \
      --mount "type=bind,src=$tmp/synthetic-model,dst=/fixture" \
      --mount "type=bind,src=$root/scripts/ci/create_synthetic_embedding_model.py,dst=/run/create-model.py,readonly" \
      --env HF_HUB_OFFLINE=1 --env TRANSFORMERS_OFFLINE=1 --env HF_HOME=/tmp/huggingface \
      --entrypoint python "$KV_APP_IMAGE" /run/create-model.py
    export KV_MODEL_DIR="$tmp/synthetic-model/model"
    export KV_MODEL_MANIFEST="$tmp/synthetic-model/model.json"
    KV_MODEL_ID=$(sha256sum "$KV_MODEL_MANIFEST" | cut -d ' ' -f 1)
    export KV_MODEL_ID
    # Exercise the actual lazy provider in a fresh CPU-limited container, with
    # no external model or database. Compare with an explicit one-thread override.
    thread_probe() {
        docker run --rm --cpus=2 --network none --read-only --tmpfs /tmp:mode=1777 \
          --cap-drop ALL --security-opt no-new-privileges \
          --mount "type=bind,src=$KV_MODEL_DIR,dst=/model,readonly" \
          --env HF_HUB_OFFLINE=1 --env TRANSFORMERS_OFFLINE=1 --env HF_HOME=/tmp/huggingface \
          "$@" --entrypoint python "$KV_APP_IMAGE" -c '
import asyncio, json, os
from knowledge_vault.embeddings.providers import SentenceTransformerProvider

vectors = asyncio.run(SentenceTransformerProvider("/model", 384).embed(["fixture router"]))
import torch
expected = min(2, len(os.sched_getaffinity(0)))
if os.environ["KV_TEST_OVERRIDE"] == "1":
    expected = 1
assert int(os.environ["OMP_NUM_THREADS"]) == expected
assert torch.get_num_threads() == expected
assert len(vectors) == 1 and len(vectors[0]) == 384
print(json.dumps(vectors[0]))
'
    }
    thread_probe --env KV_TEST_OVERRIDE=0 > "$tmp/threads-default.json"
    thread_probe --env KV_TEST_OVERRIDE=1 --env OMP_NUM_THREADS=1 > "$tmp/threads-one.json"
    uv run python - "$tmp/threads-default.json" "$tmp/threads-one.json" <<'PY'
import json
import math
import sys

with open(sys.argv[1]) as first, open(sys.argv[2]) as second:
    a, b = json.load(first), json.load(second)
cosine = sum(x*y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))
assert cosine >= 0.99999, cosine
print("CPU quota and explicit override: synthetic embedding cosine parity passed")
PY
fi
sh "$root/deploy/standalone/check-config.sh"
compose up -d db
db=$(compose ps -q db)
test -n "$db"
attempt=0
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$db")" = healthy ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 60 ]; then echo 'Database did not become healthy' >&2; exit 1; fi
    sleep 2
done
compose up -d api
api=$(compose ps -q api)
test -n "$api"
attempt=0
until docker exec "$api" python -c "import urllib.error,urllib.request; exec('try:\n urllib.request.urlopen(\"http://127.0.0.1:8000/health/ready\")\nexcept urllib.error.HTTPError as e:\n assert e.code == 503\nelse:\n raise AssertionError(\"unmigrated schema was ready\")')"; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then echo 'API did not fail closed before migration' >&2; exit 1; fi
    sleep 2
done
compose --profile migration run --no-deps migrate
compose up -d api worker
attempt=0
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$api")" = healthy ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 60 ]; then echo 'API did not become healthy after migration' >&2; exit 1; fi
    sleep 2
done
compose up -d gateway
wait_gateway
uv run --locked python "$root/scripts/ci/standalone_gateway_client.py"
compose restart db api worker gateway
attempt=0
until [ "$(docker inspect --format '{{.State.Health.Status}}' "$api")" = healthy ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 60 ]; then echo 'API did not recover after restart' >&2; exit 1; fi
    sleep 2
done
wait_gateway
# New process: a successful read checks the database volume survived the restart.
KV_TEST_READ_ONLY=1 uv run --locked python "$root/scripts/ci/standalone_gateway_client.py"
if [ "${KV_TEST_REPLACEMENT:-}" = 1 ]; then
    sh "$root/scripts/ci/standalone_replacement_test.sh" "$project" "$db"
fi
if [ "${KV_TEST_NETWORK_ISOLATION:-}" = 1 ]; then
    api_ip=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$api")
    db_ip=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$db")
    test -n "$api_ip" && test -n "$db_ip"
    docker run --network bridge --read-only --cap-drop ALL --security-opt no-new-privileges \
      --mount "type=bind,src=$root/scripts/ci/standalone_negative_reachability.py,dst=/run/check-network.py,readonly" \
      --entrypoint python "$KV_APP_IMAGE" /run/check-network.py "$api_ip" "$db_ip"
fi
if [ "${KV_APP_RECOVERY_REHEARSAL:-}" = 1 ]; then
    sh "$root/scripts/ci/standalone_app_recovery.sh" "$project" "$tmp" "$KV_APP_IMAGE"
fi
