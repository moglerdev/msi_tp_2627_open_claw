# Hermes profiles

Persona (`SOUL.md`), settings (`config.yaml`) and description (`profile.yaml`) of every
Hermes profile on the Hermes host, kept in git so a change to a bot's behaviour is
reviewed like code and can be traced back when benchmark numbers move.

**A merge to `main` that changes `profiles/` is deployed to the live bots automatically**
(workflow [`hermes-deploy.yml`](../../.github/workflows/hermes-deploy.yml), see
[Automatic deploy](#automatic-deploy)). Review such PRs like code: `config.yaml` can start
MCP servers, i.e. run any command as the bot user on the Hermes host.
Background on the gateway and its pitfalls: [`docs/hermes-profiles.md`](../../docs/hermes-profiles.md).

```
infra/hermes/
├── profiles/
│   ├── default/          # ~/.hermes itself (the main "hermes" bot)
│   └── <profile>/        # ~/.hermes/profiles/<profile>
├── deploy.env.example    # names of the values sync.py fills in
├── sync.sh               # run this, on your machine
└── sync.py               # runs on the host: sent by sync.sh, or as the CI deploy key's command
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

Workflow: edit here → PR → review → merge → deployed by CI. If you had to change something
on the host directly, `sync.sh pull` and open a PR, so the repo stays the source of truth.
`pull` replaces deploy values and inline keys with placeholders, but it can't know every
name: read `git diff infra/hermes` before committing (hostnames in comments, user names).

## Automatic deploy

[`hermes-deploy.yml`](../../.github/workflows/hermes-deploy.yml) runs after every merge to
`main` that touches `infra/hermes/profiles/**`, and by hand under *Actions → Deploy Hermes
profiles → Run workflow*. It runs on the GPU server's runner, the only one that can reach
the Hermes host. That runner does one job at a time, so a deploy waits while a benchmark
runs.

The runner sends a tar of `profiles/` over SSH with a deploy key that is locked down on the
host (`restrict`, `from=`, forced command). It can only run `~/.hermes-deploy/sync.py
receive`, which:

- accepts nothing but `<profile>/SOUL.md`, `config.yaml`, `profile.yaml` (no links, no
  other names, no paths outside, at most 5 MiB) for profiles that already exist,
- fills in the host's own `deploy.env` values and needs every `${KEY}` in the profile's
  `.env`,
- writes all files or none, keeps `.bak` copies, and logs file names only (the Actions log
  is public).

A change to `sync.py` does **not** reach the host this way: an admin runs
`infra/hermes/sync.sh install` after it is merged.

What the key can't prevent: whatever passes review and lands in `profiles/` runs on the
host, `config.yaml` included. Branch protection (one other approval) is the guard.

### Setup (once)

1. On your machine, outside the repo, create the key pair:
   ```bash
   ssh-keygen -t ed25519 -N '' -C hermes-deploy-ci -f ~/hermes-deploy
   ```
2. On the Hermes host, append one line to `~/.ssh/authorized_keys` of the bot user
   (`<gpu-host-address>` = the address the GPU server connects from):
   ```
   restrict,from="<gpu-host-address>",command="python3 ~/.hermes-deploy/sync.py receive" ssh-ed25519 AAAA… hermes-deploy-ci
   ```
3. `infra/hermes/sync.sh install` (copies `sync.py` to `~/.hermes-deploy/`).
4. On GitHub: *Settings → Environments → New environment* `hermes`, *Deployment branches*:
   only `main`. Add three environment secrets:
   - `HERMES_DEPLOY_KEY`: the content of `~/hermes-deploy` (private key)
   - `HERMES_KNOWN_HOSTS`: the host's line from your `~/.ssh/known_hosts`
     (`ssh-keygen -F <hermes-host>`), so the runner trusts only that host key
   - `HERMES_DEPLOY_TARGET`: `<user>@<hermes-host>`
5. Delete `~/hermes-deploy` locally, then *Run workflow* once: it should end with
   `0 file(s) written, 0 problem(s)`.

To revoke: delete the line in `authorized_keys`.

## One-time setup on the host

Done on the current host (2026-12-10). Only needed again for a new host:

1. Create `~/.hermes/deploy.env` from [`deploy.env.example`](deploy.env.example)
   (`chmod 600`), with a `profiles/gauss/deploy.env` for its larger `MM_ALLOWED_USERS` and
   `profiles/daten-test/deploy.env` for `ALLOWED_SENDER`. `pull` refuses to run without it.
2. Two keys are still written inline in `config.yaml` on the host: `REQUESTY_API_KEY`
   (`gauss`) and `OPENROUTER_API_KEY` in the `alpaca_paper` MCP env of the nemotron trader.
   Add each to that profile's `.env` before the first `apply`.
3. Every key a template names as `${NAME}` must be in that profile's `.env`;
   `sync.sh diff` lists any that are missing. When it shows only the changes you expect,
   `apply`.
