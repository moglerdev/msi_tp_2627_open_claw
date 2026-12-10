#!/usr/bin/env bash
# Install and register the GitHub Actions runner that runs the benchmark workflow.
# Run it on the GPU server AS THE RUNNER USER (not root). Full guide: README.md here.
#
#   RUNNER_TOKEN=<token> ./setup-runner.sh      # or without RUNNER_TOKEN: it asks
#
# Optional variables, defaults in brackets:
#   REPO_URL        [https://github.com/moglerdev/msi_tp_2627_open_claw]
#   RUNNER_NAME     [gpu-runner]  shown in GitHub and in every result; keep it neutral,
#                                 never the hostname (the repo and its logs are public)
#   RUNNER_LABELS   [gpu]         must match "runs-on" in .github/workflows/benchmarks.yml
#   RUNNER_DIR      [$HOME/actions-runner]
#   RUNNER_VERSION  [latest]      e.g. 2.339.0
#
# Running it again re-registers the runner (same name is replaced), it keeps the files.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/moglerdev/msi_tp_2627_open_claw}"
RUNNER_NAME="${RUNNER_NAME:-gpu-runner}"
RUNNER_LABELS="${RUNNER_LABELS:-gpu}"
RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner}"
RUNNER_VERSION="${RUNNER_VERSION:-latest}"

die() { echo "error: $*" >&2; exit 1; }

[[ $EUID -ne 0 ]] || die "run this as the runner user, not as root (see README.md)"
for cmd in curl tar git sha256sum; do
  command -v "$cmd" >/dev/null || die "$cmd is missing, install it first"
done
git lfs version >/dev/null 2>&1 || die "git-lfs is missing: sudo apt install git-lfs"

case "$(uname -m)" in
  x86_64) arch=x64 ;;
  aarch64) arch=arm64 ;;
  *) die "unsupported CPU architecture $(uname -m)" ;;
esac

if [[ -z "${RUNNER_TOKEN:-}" ]]; then
  echo "Get a token: GitHub repo -> Settings -> Actions -> Runners -> New self-hosted runner"
  read -rsp "Registration token: " RUNNER_TOKEN
  echo
fi
[[ -n "$RUNNER_TOKEN" ]] || die "no registration token given"

# --- download (skipped if already there) -----------------------------------
mkdir -p "$RUNNER_DIR"
cd "$RUNNER_DIR"
if [[ ! -x ./config.sh ]]; then
  if [[ "$RUNNER_VERSION" == latest ]]; then
    release_api="https://api.github.com/repos/actions/runner/releases/latest"
  else
    release_api="https://api.github.com/repos/actions/runner/releases/tags/v${RUNNER_VERSION#v}"
  fi
  release_json="$(curl -fsSL "$release_api")"
  version="$(grep -o '"tag_name": *"v[^"]*"' <<<"$release_json" | grep -o '[0-9][0-9.]*')"
  expected_sha="$(grep -o "BEGIN SHA linux-${arch} -->[0-9a-f]\{64\}" <<<"$release_json" \
    | grep -o '[0-9a-f]\{64\}$')" || die "no checksum for linux-${arch} in the release notes"
  tarball="actions-runner-linux-${arch}-${version}.tar.gz"

  echo "Downloading runner ${version} ..."
  curl -fsSL -o "$tarball" \
    "https://github.com/actions/runner/releases/download/v${version}/${tarball}"
  echo "${expected_sha}  ${tarball}" | sha256sum --check --quiet \
    || die "checksum mismatch, download deleted"
  tar xzf "$tarball"
  rm -f "$tarball"
fi

# --- register ---------------------------------------------------------------
./config.sh --unattended --replace \
  --url "$REPO_URL" \
  --token "$RUNNER_TOKEN" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --work _work

git lfs install --skip-repo >/dev/null

cat <<EOF

Runner registered as "${RUNNER_NAME}" with labels: self-hosted, Linux, ${arch^^}, ${RUNNER_LABELS}

Last step, as an admin with sudo (installs it as a systemd service that survives reboots):

  cd ${RUNNER_DIR}
  sudo ./bin/installdependencies.sh      # only needed once, installs libicu etc.
  sudo ./svc.sh install ${USER}
  sudo ./svc.sh start
  sudo ./svc.sh status

EOF
