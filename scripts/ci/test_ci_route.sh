#!/usr/bin/env bash
# Exercise real Git candidate diffs in an isolated temporary repository, not a live PR.
set -euo pipefail
root=$(/usr/bin/git rev-parse --show-toplevel)
temporary=$(mktemp -d)
trap 'rm -rf -- "$temporary"' EXIT
mkdir "$temporary/repo"
cd "$temporary/repo"
git init -q
git config --local user.name 'CI route fixture'
git config --local user.email 'fixture@example.invalid'
mkdir -p docs src/knowledge_vault/services
printf 'baseline\n' > src/knowledge_vault/services/ingestion.py
git add .
git -c commit.gpgsign=false commit -qm baseline
base=$(git rev-parse HEAD)
export PYTHONPATH="$root"
export GITHUB_EVENT_NAME=pull_request GITHUB_EVENT_PATH="$temporary/event.json"
export GITHUB_OUTPUT="$temporary/outputs"
printf '{"pull_request":{"base":{"sha":"%s"}}}\n' "$base" > "$GITHUB_EVENT_PATH"
check() {
    local expected="$1"
    shift
    : > "$GITHUB_OUTPUT"
    python3 -m scripts.ci.ci_policy plan
    local actual
    actual=$(sed -n 's/=true$//p' "$GITHUB_OUTPUT" | paste -sd ',' -)
    [[ "$actual" == "$expected" ]] || {
        printf 'Expected route %s, got %s\n' "$expected" "$actual" >&2
        exit 1
    }
    [[ "$(wc -l < "$GITHUB_OUTPUT")" == 6 ]]
}
commit() {
    git add -A
    git -c commit.gpgsign=false commit -qm fixture
}
printf 'docs\n' > docs/note.md
commit
check ""
git checkout -q --detach "$base"
printf 'changed\n' >> src/knowledge_vault/services/ingestion.py
commit
check app
git checkout -q --detach "$base"
mkdir -p docs
git mv src/knowledge_vault/services/ingestion.py docs/moved.md
commit
check app
git checkout -q --detach "$base"
mkdir -p scripts
printf 'backup\n' > scripts/backup.sh
commit
check backup
git checkout -q --detach "$base"
printf 'shared\n' > unknown.txt
commit
check app,apple,backup,dashboard,platform
printf '{"pull_request":{"base":{"sha":"bad"}}}\n' > "$GITHUB_EVENT_PATH"
check app,apple,backup,dashboard,platform,release
echo 'Real Git candidate route contract passed.'
