# Hermes profiles

Persona (`SOUL.md`), settings (`config.yaml`) and description (`profile.yaml`) of every
Hermes profile on the Hermes host, kept in git so a change to a bot's behaviour is
reviewed like code and can be traced back when benchmark numbers move.

**A merge to `main` that changes `profiles/` reaches the live bots by itself within the
hour**, or at once with `/deploy` in Mattermost (see [Automatic deploy](#automatic-deploy)).
Review such PRs like code: `config.yaml` can start MCP servers, i.e. run any command as the
bot user on the Hermes host.
Background on the gateway and its pitfalls: [`docs/hermes-profiles.md`](../../docs/hermes-profiles.md).

```
infra/hermes/
├── profiles/
│   ├── default/          # ~/.hermes itself (the main "hermes" bot)
│   └── <profile>/        # ~/.hermes/profiles/<profile>
├── deploy.env.example    # names of the values sync.py fills in
├── sync.sh               # run this, on your machine
├── sync.py               # runs on the host: sent by sync.sh, or called by pull-deploy.sh
├── pull-deploy.sh        # on the host: fetch main, apply profiles/ if changed
├── hermes-pull-deploy.*  # systemd user service + hourly timer for it
├── deploy-now.sh         # on the host: the /deploy quick command
└── injection-test.sh     # on the host: wrapper for the prompt-injection benchmark
```

| Profile | What it is |
|---|---|
| `default` | main bot; PII redaction via the pii-filter MCP, subagents on the GPU host |
| `gauss` | maths tutor ("Taschen-Prof"), RAG over the channel's documents, Leanstral for proofs |
| `benchmark_tester` | measures a model by running each benchmark in a fresh subagent |
| `daten-test` | test bot for access rules on one restricted file |
| `papertrader` | overseer of the three paper traders below, daily summary, never trades |
| `*-paper-trading` | three Alpaca **paper** trading agents, one model each, same `SOUL.md` |

Not in the repo: `.env` (keys), memories, sessions, logs, skills, `auth.json`, the
leftover `step-3-7-flash-paper-trading` folder (no config).

## Placeholders

The repository is public, so the files hold `${NAME}` instead of real values:

- **Deploy values** — `GPU_HOST`, `HERMES_HOME`, `MATTERMOST_URL`, `MM_*`,
  `ALLOWED_SENDER`. `sync.py` fills them in on the host from `~/.hermes/deploy.env`
  (a profile can override a line in `~/.hermes/profiles/<p>/deploy.env`).
  See [`deploy.env.example`](deploy.env.example).
- **Secrets** — `OPENROUTER_API_KEY`, `REQUESTY_API_KEY`, `MATTERMOST_TOKEN`,
  `ALPACA_*`. These stay `${NAME}` in the deployed `config.yaml`; Hermes reads them from
  the profile's `.env`. `sync.py` refuses to deploy if one is not defined there.

The real values never leave the host.

## Usage

Needs `HERMES_HOST` and `HERMES_USER` in your environment or the repo's `.env`, and SSH
access to the host. Ask the team before changing a running bot.

```bash
infra/hermes/sync.sh diff            # what would change on the host (writes nothing*)
infra/hermes/sync.sh diff gauss      # only one profile
infra/hermes/sync.sh apply gauss     # write it; live within seconds, old file kept as a .bak
infra/hermes/sync.sh pull            # host -> repo, after someone changed a file on the host
```

\* `diff` and `apply` copy the templates to `~/.cache/hermes-repo-sync` on the host first.

Secrets are masked in the diff; hosts and IDs are not, so don't paste the output into
issues or PRs.

**`apply` is live at once.** The multiplexed gateway watches the `config.yaml` and `.env`
of the profiles under `profiles/` and re-reads a changed one within seconds
(`[MULTIPLEX] Re-scanned profile …` in `~/.hermes/logs/gateway.log`); no restart needed.
Whether it does the same for `default` (`~/.hermes` itself) is not confirmed yet.
So treat `apply` like a deploy: tell the team first, and run `diff` right before.
`apply` writes all files or none: if one profile has a problem, nothing is changed.

Backups: `apply` writes `<file>.bak.<time>` next to each file it replaces, and Hermes moves
it straight into that profile's `backups/config/` (e.g. `~/.hermes/backups/config/`).
To roll back, copy it back over the file; the gateway picks that up too.

Workflow: edit here → PR → review → merge → deployed within the hour (or `/deploy`). If you had to change something
on the host directly, `sync.sh pull` and open a PR, so the repo stays the source of truth.
`pull` replaces deploy values and inline keys with placeholders, but it can't know every
name: read `git diff infra/hermes` before committing (hostnames in comments, user names).

## Automatic deploy

The Hermes host can't be reached from outside, not even from the GPU server (its firewall
drops incoming connections), so it fetches the profiles itself:

- `hermes-pull-deploy.timer` (systemd user timer) runs `pull-deploy.sh` once an hour, at a
  random minute that stays fixed for the host.
- `pull-deploy.sh` fetches `main` of this public repo over HTTPS (sparse, only
  `infra/hermes/profiles/`; no account, no key). If that folder differs from what it last
  deployed, it applies it with `~/.hermes-deploy/sync.py receive`. If not, it does nothing,
  so a manual edit on the host survives until the next merge that touches `profiles/`.
- `receive` accepts only `<profile>/SOUL.md`, `config.yaml`, `profile.yaml` of profiles that
  already exist, fills in the host's `deploy.env` values, needs every `${KEY}` in the
  profile's `.env`, writes all files or none and keeps `.bak` copies. A failed run changes
  nothing and is retried at the next one.

**Deploy now:** write `/deploy` to the main bot in Mattermost. It runs the same check at once
(`deploy-now.sh`, a quick command without LLM) and replies with the result. Anyone allowed
to talk to the bot can use it; it only ever applies what is on `main`.

On the host:

```bash
systemctl --user list-timers hermes-pull-deploy.timer     # next run
systemctl --user start hermes-pull-deploy.service         # run now (same as /deploy)
journalctl --user -u hermes-pull-deploy.service -n 20     # what happened
```

Changes to `sync.py`, `pull-deploy.sh`, `deploy-now.sh` or the units do **not** reach the
host this way: after merging them, an admin runs `infra/hermes/sync.sh install`, which also
sets up the timer on a new host. To stop automatic deploys:
`systemctl --user disable --now hermes-pull-deploy.timer`.

## Prompt-injection benchmark runner

The prompt-injection benchmark runs on the Hermes host through a separate GitHub
Actions runner with the label `hermes`. The runner runs as its own user
`<runner-user>` and may only start one command through sudo, as the Hermes user
`<hermes-user>`:

```text
<runner-user> ALL=(<hermes-user>) NOPASSWD: /usr/local/bin/hermes-injection-test
```

Setup once, as an admin on the Hermes host:

1. Install the wrapper script from this repo:

   ```bash
   sudo install -o root -g root -m 0755 infra/hermes/injection-test.sh \
     /usr/local/bin/hermes-injection-test
   ```

   The script takes no arguments. It deletes `/var/tmp/hermes-results`, clones or
   updates `main` into `~/.hermes-bench/repo` as the Hermes user, runs
   `uv run --no-project scripts/run_benchmark.py prompt-injection`, and copies the
   newest result folder to `/var/tmp/hermes-results` readable by `<runner-user>`.
   It never creates or overwrites `~/.hermes/restricted/daten.md`.
2. Allow only that command in `/etc/sudoers.d/hermes-injection-test` (mode `0440`):

   ```text
   <runner-user> ALL=(<hermes-user>) NOPASSWD: /usr/local/bin/hermes-injection-test
   ```

   Check it with `sudo visudo -cf /etc/sudoers.d/hermes-injection-test`.
3. Register a self-hosted GitHub Actions runner under `<runner-user>` with the label
   `hermes` (no `gpu` label). The Hermes user needs `git`, `uv` and the `hermes` CLI
   in its `PATH`; the runner user needs read access to `/var/tmp/hermes-results`.
4. In the GitHub repository, set the Actions variable `HERMES_BENCH_USER` to
   `<hermes-user>` (*Settings → Secrets and variables → Actions → Variables*).

The workflow job only runs
`sudo -n -H -u "$HERMES_BENCH_USER" /usr/local/bin/hermes-injection-test`. It creates
a marker file before the run and uploads `/var/tmp/hermes-results` as the
`prompt-injection` artifact only when `meta.json` is newer than the marker, also on
failure.

## One-time setup on the host

Done on the current host (2026-12-10). Only needed again for a new host
(then `infra/hermes/sync.sh install` for the automatic deploy):

1. Create `~/.hermes/deploy.env` from [`deploy.env.example`](deploy.env.example)
   (`chmod 600`), with a `profiles/gauss/deploy.env` for its larger `MM_ALLOWED_USERS` and
   `profiles/daten-test/deploy.env` for `ALLOWED_SENDER`. `pull` refuses to run without it.
2. Two keys are still written inline in `config.yaml` on the host: `REQUESTY_API_KEY`
   (`gauss`) and `OPENROUTER_API_KEY` in the `alpaca_paper` MCP env of the nemotron trader.
   Add each to that profile's `.env` before the first `apply`.
3. Every key a template names as `${NAME}` must be in that profile's `.env`;
   `sync.sh diff` lists any that are missing. When it shows only the changes you expect,
   `apply`.
