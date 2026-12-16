# GitHub Actions runner on the GPU server

The benchmark workflow ([`.github/workflows/benchmarks.yml`](../../.github/workflows/benchmarks.yml))
runs its benchmark jobs on a **self-hosted runner** on the GPU server (`<gpu-host>`), so the
benchmarks can reach the LLM server and the proxy there. This page is the one-time setup.
How to add or change benchmarks: [`benchmarks/README.md`](../../benchmarks/README.md).

The runner only talks *out* to GitHub over HTTPS (no open port, works behind the HTWG
firewall). It picks up a job, runs it, and waits for the next.

**Current setup:** the runner runs as a systemd service inside an **LXD container**
(`gh-runner`) on the GPU server. The container is unprivileged (root inside is a normal
user on the host) and only sees the host ports that are forwarded to it.

```
GPU server (<gpu-host>)
├── llama-server :8080, PII service :9111, … (Docker / native, unchanged)
└── LXD container gh-runner
    ├── user "runner" → GitHub Actions runner (systemd service)
    └── 127.0.0.1:8080, :9111  ── proxy devices ──► the same ports on the host
```

## 1. Before you start: security (public repo!)

GitHub warns against self-hosted runners on public repositories, because a pull request
from a fork could add its own workflow and run any code on our server. Do all of this
**before** registering the runner:

1. *Settings → Actions → General → Approval for running fork pull request workflows*:
   **Require approval for all external contributors**. A fork PR then never runs until a
   team member clicks *Approve and run* after reading it. (Set for this repo on 2026-12-10.)
2. Same page, *Workflow permissions*: **Read repository contents and packages permissions**.
3. Never add a `pull_request` trigger to a workflow that uses `runs-on: [self-hosted, …]`.
4. Don't run the runner as root, and never give it the Docker socket or the `docker`,
   `lxd`, `render` or `video` group: the benchmarks only send HTTP requests.
5. Everything a job prints or uploads is public. The same goes for this repo: write
   `<gpu-host>`, `<token>` etc. instead of real hostnames, IPs, user names or tokens
   (see "Secrets & privacy" in [AGENTS.md](../../AGENTS.md)).

Ask in the team chat before changing anything on the GPU server; it is shared.

## 2. Install (LXD container)

### 2.1 On the GPU server, as an admin

Install LXD once (`lxd init` sets up LXD for the whole machine, the directory doesn't
matter; `--minimal` creates a storage pool and the bridge `lxdbr0`):

```bash
sudo snap install lxd
sudo lxd init --minimal
```

Docker blocks forwarded traffic, which cuts the container off from the internet. Install
the unit [`lxd-docker-forward.service`](lxd-docker-forward.service) **on the host** (not in
the container); it lets the LXD bridge through and survives reboots:

```bash
sudo curl -fsSL -o /etc/systemd/system/lxd-docker-forward.service \
  https://raw.githubusercontent.com/moglerdev/msi_tp_2627_open_claw/main/infra/github-runner/lxd-docker-forward.service
sudo systemctl daemon-reload
sudo systemctl enable --now lxd-docker-forward.service
sudo iptables -S DOCKER-USER     # should list the two lxdbr0 rules
```

If `ufw` is active (`sudo ufw status`), also run
`sudo ufw allow in on lxdbr0` and `sudo ufw route allow in on lxdbr0`.

Create the container (starts with the host, at most 4 GiB RAM: host RAM is scarce) and
forward the host services the benchmarks need. Inside the container they appear on
`127.0.0.1`, so `benchmarks/ci.toml` works unchanged:

```bash
sudo lxc launch ubuntu:24.04 gh-runner -c boot.autostart=true -c limits.memory=4GiB
sudo lxc config device add gh-runner llm   proxy bind=container listen=tcp:127.0.0.1:8080 connect=tcp:127.0.0.1:8080
sudo lxc config device add gh-runner pii   proxy bind=container listen=tcp:127.0.0.1:9111 connect=tcp:127.0.0.1:9111
```

A new benchmark needs another service? Forward its port the same way (one device per
port, any unique device name). `sudo lxc config device show gh-runner` lists them.

### 2.2 Inside the container

Open a root shell in the container and create the user the runner runs as:

```bash
sudo lxc exec gh-runner -- bash
apt update && apt install -y git git-lfs curl
useradd --create-home --shell /bin/bash runner
su - runner
```

Get a registration token: GitHub repo → *Settings → Actions → Runners → New self-hosted
runner*, the value after `--token` under *Configure* (valid for one hour, needed only once;
never paste it into the repo or the team chat). Or with the CLI on your own machine:

```bash
gh api -X POST repos/moglerdev/msi_tp_2627_open_claw/actions/runners/registration-token --jq .token
```

As `runner`, download and run [`setup-runner.sh`](setup-runner.sh). It downloads the runner
(checksum verified) and registers it as `gpu-runner` with the label `gpu`:

```bash
curl -fsSLO https://raw.githubusercontent.com/moglerdev/msi_tp_2627_open_claw/main/infra/github-runner/setup-runner.sh
chmod +x setup-runner.sh
RUNNER_TOKEN=<token> ./setup-runner.sh
exit
```

Back as root in the container, install it as a service (no `sudo` needed, you are root):

```bash
cd /home/runner/actions-runner
./bin/installdependencies.sh
./svc.sh install runner
./svc.sh start
./svc.sh status        # should say: active (running)
```

Prefer GitHub's own commands from the *New self-hosted runner* page? That works too:
run them as `runner`, press Enter for the runner group (only *Default* exists for a
personal repo), name it `gpu-runner`, add the label `gpu`. Then install the service as
above; don't use `./run.sh`, it stops when you close the terminal.

## 3. Alternative: directly on the host (no LXD)

Same steps without the container: create a user without sudo on the host
(`sudo useradd --create-home --shell /bin/bash <runner-user>`), run `setup-runner.sh` as
that user, then as admin `cd ~<runner-user>/actions-runner && sudo ./bin/installdependencies.sh
&& sudo ./svc.sh install <runner-user> && sudo ./svc.sh start`. No port forwarding or
`lxd-docker-forward.service` needed, but jobs see every service on the host.

## 4. Check that it works

1. GitHub → *Settings → Actions → Runners*: `gpu-runner` is listed as **Idle**, or
   `gh api repos/moglerdev/msi_tp_2627_open_claw/actions/runners --jq '.runners[] | .name + " " + .status'`.
2. *Actions → Benchmarks → Run workflow* (only shown once the workflow is on `main`),
   type `llm-smoke`, start it. It should be green within a minute. If it is red, the LLM
   server is not running or port 8080 is not forwarded into the container.
3. Run it again with an empty field to run all enabled benchmarks.

## Settings that only live on the server

Values that differ per machine or are secret can go into `/home/runner/actions-runner/.env`
inside the container (one `KEY=value` per line). Every job sees them; they win over `[env]`
in `benchmarks/ci.toml`. Restart the service after a change (`./svc.sh stop && ./svc.sh start`).
Prefer GitHub secrets for anything the team should be able to change without SSH.

## Day to day (on the GPU server)

| Task | Command |
|---|---|
| is the container running? | `sudo lxc list gh-runner` |
| runner status | `sudo lxc exec gh-runner -- systemctl status 'actions.runner.*'` |
| runner logs | `sudo lxc exec gh-runner -- journalctl -u 'actions.runner.*' -f` |
| shell in the container | `sudo lxc exec gh-runner -- bash` |
| restart the runner | `sudo lxc exec gh-runner -- systemctl restart 'actions.runner.*'` |
| forwarded ports | `sudo lxc config device show gh-runner` |
| re-register (new name/labels) | in the container as `runner`: `RUNNER_NAME=… RUNNER_TOKEN=… ./setup-runner.sh` |
| remove completely | in the container: `./svc.sh stop && ./svc.sh uninstall`, as `runner` `./config.sh remove --token <removal-token>`; then on the host `sudo lxc delete --force gh-runner` |

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| job stays *Queued* | runner offline (see status above) or its labels don't match `runs-on` |
| runner offline after a reboot | `systemctl status lxd-docker-forward.service` and `sudo lxc list`: forward rules missing or container not started (`boot.autostart`) |
| downloads in the container hang at 0 bytes | Docker blocks the bridge: install `lxd-docker-forward.service` (2.1) |
| `Must not run with sudo` | `config.sh`/`setup-runner.sh` was run as root; run it as `runner` |
| `runner group not found` | type nothing at the runner group prompt, just press Enter |
| benchmark can't reach `127.0.0.1:<port>` | that port is not forwarded into the container, see 2.1 |
| checkout fails with `git-lfs` | `apt install git-lfs` in the container, then restart the runner |
| nightly runs stopped | GitHub disables `schedule` after 60 days without commits in a public repo: *Actions → Benchmarks → Enable workflow* |
| numbers worse than usual | someone else is using the GPU, see `docs/gpu-server.md` |
