#!/bin/sh
set -eu

destination="${1:?destination directory is required}"
# Select the native Linux assets before creating state or attempting any downloads. Keep each
# architecture's release checksums explicit: an ARM runner must never execute an amd64 scanner.
case "$(uname -s):$(uname -m)" in
  Linux:x86_64|Linux:amd64)
    gitleaks_asset=gitleaks_8.30.1_linux_x64.tar.gz
    gitleaks_sha=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
    hadolint_asset=hadolint-linux-x86_64
    hadolint_sha=c7187db94eeeeca956519a6af171adc31453941a1e777961f6e680f697c8c507
    trivy_asset=trivy_0.74.0_Linux-64bit.tar.gz
    trivy_sha=2ae6fe3ee734b7fdf11335663e18c75ea12dccc76062f09f164a3b0f8be4371a
    syft_asset=syft_1.51.1_linux_amd64.tar.gz
    syft_sha=8fcb33017a0dc1058298c923c436d19dfa68ae93968e0b423248542e3afb9fc3
    actionlint_asset=actionlint_1.7.12_linux_amd64.tar.gz
    actionlint_sha=8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
    ;;
  Linux:aarch64|Linux:arm64)
    gitleaks_asset=gitleaks_8.30.1_linux_arm64.tar.gz
    gitleaks_sha=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
    hadolint_asset=hadolint-linux-arm64
    hadolint_sha=f6198ef8090f404dbb771abfee086eb8c48ac177f30da7fd3510aca35b344b5d
    trivy_asset=trivy_0.74.0_Linux-ARM64.tar.gz
    trivy_sha=b94ce1976bbf3c15b514b605ee88be7c6d94a29be2302847ff01cb794d47aad5
    syft_asset=syft_1.51.1_linux_arm64.tar.gz
    syft_sha=a7fd2b784e6664acd44719270574f6cd8c6864fc2b1700bf9099bd1cccda7d7f
    actionlint_asset=actionlint_1.7.12_linux_arm64.tar.gz
    actionlint_sha=325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6
    ;;
  *)
    echo 'Security tools require native Linux amd64 or arm64' >&2
    exit 1
    ;;
esac
mkdir -p "${destination}"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT INT TERM

download() {
  url="$1"
  output="$2"
  expected="$3"
  curl --fail --silent --show-error --location "${url}" --output "${work}/${output}"
  actual="$(sha256sum "${work}/${output}" | cut -d ' ' -f 1)"
  test "${actual}" = "${expected}"
}

download \
  "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/${gitleaks_asset}" \
  gitleaks.tar.gz "${gitleaks_sha}"
tar -xzf "${work}/gitleaks.tar.gz" -C "${destination}" gitleaks

download \
  "https://github.com/hadolint/hadolint/releases/download/v2.15.1/${hadolint_asset}" \
  hadolint "${hadolint_sha}"
install -m 0755 "${work}/hadolint" "${destination}/hadolint"

download \
  "https://github.com/aquasecurity/trivy/releases/download/v0.74.0/${trivy_asset}" \
  trivy.tar.gz "${trivy_sha}"
tar -xzf "${work}/trivy.tar.gz" -C "${destination}" trivy

download \
  "https://github.com/anchore/syft/releases/download/v1.51.1/${syft_asset}" \
  syft.tar.gz "${syft_sha}"
tar -xzf "${work}/syft.tar.gz" -C "${destination}" syft

download \
  "https://github.com/rhysd/actionlint/releases/download/v1.7.12/${actionlint_asset}" \
  actionlint.tar.gz "${actionlint_sha}"
tar -xzf "${work}/actionlint.tar.gz" -C "${destination}" actionlint

chmod 0755 "${destination}/gitleaks" "${destination}/trivy" "${destination}/syft" \
  "${destination}/actionlint"
