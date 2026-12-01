#!/bin/sh
# Disposable offline key signatures. No registry, OIDC, TSA or transparency publication.
# Caller bounds the whole run with timeout; file paths are trusted local candidate artifacts.
set -eu
test "$#" -gt 0
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export COSIGN_PASSWORD=
cosign generate-key-pair --output-key-prefix "$work/key" > /dev/null
cosign generate-key-pair --output-key-prefix "$work/wrong" > /dev/null
count=0
for asset in "$@"; do
  test -f "$asset"
  test ! -L "$asset"
  cosign sign-blob --yes --key "$work/key.key" --use-signing-config=false \
    --oidc-disable-ambient-providers \
    --new-bundle-format=false --tlog-upload=false \
    --output-signature "$work/signature" "$asset" > /dev/null
  cosign verify-blob --key "$work/key.pub" --signature "$work/signature" \
    --insecure-ignore-tlog "$asset" > /dev/null
  if cosign verify-blob --key "$work/wrong.pub" --signature "$work/signature" \
    --insecure-ignore-tlog "$asset" > /dev/null 2>&1; then
    echo 'Wrong asset signing key accepted' >&2
    exit 1
  fi
  cat "$asset" > "$work/changed"
  printf '\nmodified\n' >> "$work/changed"
  if cosign verify-blob --key "$work/key.pub" --signature "$work/signature" \
    --insecure-ignore-tlog "$work/changed" > /dev/null 2>&1; then
    echo 'Modified asset accepted' >&2
    exit 1
  fi
  count=$((count + 1))
done
echo "Verified $count local asset signatures and wrong-key/modified-byte rejection; no publication"
