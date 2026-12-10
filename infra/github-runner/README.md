# GitHub Actions runner on the GPU server

The benchmark workflow ([`.github/workflows/benchmarks.yml`](../../.github/workflows/benchmarks.yml))
runs its benchmark jobs on a **self-hosted runner** on the GPU server (`<gpu-host>`), so the
benchmarks can reach the LLM server, the PII filter and the proxy on `127.0.0.1`. This page
is the one-time setup. How to add or change benchmarks: [`benchmarks/README.md`](../../benchmarks/README.md).

The runner only talks *out* to GitHub over HTTPS (no open port, works behind the HTWG
firewall). It picks up a job, runs it in `~/actions-runner/_work/`, and waits for the next.

## 1. Before you start: security (public repo!)

GitHub warns against self-hosted runners on public repositories, because a pull request
from a fork could add its own workflow and run any code on our server. Do all of this
**before** registering the runner:

1. *Settings → Actions → General → Approval for running fork pull request workflows*:
   choose **Require approval for all external contributors** (older wording:
   *all outside collaborators*). A fork PR then never runs until a team member clicks
   *Approve and run* after reading it.
2. Same page, *Workflow permissions*: **Read repository contents and packages permissions**.
3. Never add a `pull_request` trigger to a workflow that uses `runs-on: [self-hosted, …]`.
4. Run the runner as its **own user without sudo**, not in the `docker` group (that is root
   on the host) and not in `render`/`video`: the benchmarks only send HTTP requests to
   servers that are already running.
5. Everything a job prints or uploads is public. Keep hostnames, IPs, keys and personal data
   out of logs and results (see "Secrets & privacy" in [AGENTS.md](../../AGENTS.md)).

Ask in the team chat before setting this up; the GPU server is shared.

## 2. Install

On the GPU server, as an **admin with sudo**:

```bash
sudo apt install -y git git-lfs curl
sudo useradd --create-home --shell /bin/bash <runner-user>
```

Get a registration token: GitHub repo → *Settings → Actions → Runners → New self-hosted
runner* (copy only the token after `--token`; it is valid for one hour), or with the CLI:

```bash
gh api -X POST repos/moglerdev/msi_tp_2627_open_claw/actions/runners/registration-token --jq .token
```

Copy [`setup-runner.sh`](setup-runner.sh) to the server and run it **as the runner user**:

```bash
sudo -iu <runner-user>
RUNNER_TOKEN=<token> ./setup-runner.sh
exit
```

The script downloads the runner (checksum verified), registers it as `gpu-runner` with the
label `gpu`, and prints the last step. Back as the admin:

```bash
cd ~<runner-user>/actions-runner
sudo ./bin/installdependencies.sh    # once, installs libicu etc.
sudo ./svc.sh install <runner-user>
sudo ./svc.sh start
```

The runner now runs as a systemd service and comes back after a reboot. It updates itself.

## 3. Check that it works

1. GitHub → *Settings → Actions → Runners*: `gpu-runner` is listed as **Idle**.
2. *Actions → Benchmarks → Run workflow*, type `llm-smoke`, start it. It should be green
   within a minute. If it is red, the LLM server on `127.0.0.1:8080` is not running.
3. Run it again with an empty field to run all enabled benchmarks.

## Settings that only live on the server

Values that differ per machine or are secret can go into `~/actions-runner/.env` of the
runner user (one `KEY=value` per line). Every job sees them; they win over `[env]` in
`benchmarks/ci.toml`. Restart the service after a change:

```bash
sudo ./svc.sh stop && sudo ./svc.sh start
```

Prefer GitHub secrets for anything the team should be able to change without SSH.

## Day to day

| Task | Command (in `~<runner-user>/actions-runner`) |
|---|---|
| status | `sudo ./svc.sh status` |
| logs of the service | `journalctl -u 'actions.runner.*' -f` |
| stop / start | `sudo ./svc.sh stop`, `sudo ./svc.sh start` |
| re-register (new name/labels) | as the runner user: `RUNNER_NAME=… RUNNER_TOKEN=… ./setup-runner.sh` |
| remove completely | `sudo ./svc.sh stop && sudo ./svc.sh uninstall`, then as the runner user `./config.sh remove --token <removal-token>` (token from the runner's page in GitHub) |

## Troubleshooting

| Symptom | Cause |
|---|---|
| job stays *Queued* | runner offline (`sudo ./svc.sh status`) or its labels don't match `runs-on` |
| checkout fails with `git-lfs` | `sudo apt install git-lfs`, then restart the service |
| nightly runs stopped | GitHub disables `schedule` after 60 days without commits in a public repo: *Actions → Benchmarks → Enable workflow* |
| numbers worse than usual | someone else is using the GPU, see `docs/gpu-server.md` |
