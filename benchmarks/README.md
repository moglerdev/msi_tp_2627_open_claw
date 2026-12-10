# Benchmarks

| Folder / file | Content                                                    |
|---------------|------------------------------------------------------------|
| `suites/`     | Benchmark definitions: `perf`, `quality`, `extraction`     |
| `datasets/`   | Test documents (txt, pdf, …) with ground truth             |
| `results/`    | Run output (JSON/JSONL) — gitignored, never commit         |
| `ci.toml`     | Which benchmarks GitHub Actions runs on the GPU server     |

Rules for suites, results and datasets: see [AGENTS.md](../AGENTS.md#benchmarks).

## Automated runs (GitHub Actions)

The workflow [`.github/workflows/benchmarks.yml`](../.github/workflows/benchmarks.yml)
runs every benchmark listed in [`ci.toml`](ci.toml) on the GPU server: every night at
02:00 UTC, or when started by hand. The benchmarks run one after another; each one shows
up as its own job with a ✅ or ❌, a short summary and its result files.

How it works:

```
plan job (GitHub cloud)            run job, once per benchmark (GPU server)
reads benchmarks/ci.toml   ──────► scripts/run_benchmark.py <name>
-> list of enabled names             -> runs the command from ci.toml
                                     -> benchmarks/results/<name>/<timestamp>/
                                     -> summary on the run page + downloadable files
```

The runner on the GPU server is set up once, see
[`infra/github-runner/README.md`](../infra/github-runner/README.md).

### Common changes

| I want to … | Do this |
|---|---|
| add a benchmark | copy a `[[benchmark]]` block in `ci.toml`, change `name` and `command` |
| turn a benchmark off | `enabled = false` in its block |
| give it more time | `timeout_minutes = 90` in its block |
| change the LLM endpoint | `LLM_BASE_URL` under `[env]` in `ci.toml` |
| use another service on the GPU server | forward its port into the runner container first ([runner setup, 2.1](../infra/github-runner/README.md#21-on-the-gpu-server-as-an-admin)); only 8080 and 9112 are forwarded now |
| change when it runs | `cron` in `.github/workflows/benchmarks.yml` (UTC, see [crontab.guru](https://crontab.guru)) |
| also run after each merge to `main` | remove the `#` in front of the `push:` lines in the workflow |
| pass a secret (API key, …) | create it under *Settings → Secrets and variables → Actions*, then add one line to `env:` of the *Run benchmark* step |
| run one benchmark now | *Actions → Benchmarks → Run workflow*, type its name (empty = all enabled) |
| see results | open the run, click the benchmark job: summary on top, files under *Artifacts* |

Every change to `ci.toml` or the workflow goes through a normal PR. Check `ci.toml`
before pushing:

```bash
uv run --no-project scripts/run_benchmark.py --list
```

### Writing a benchmark for CI

A benchmark is any shell command. It runs from the repository root and gets:

- `RESULT_DIR`: write your result files here (JSON, Markdown, …). Everything in it is
  uploaded. `summary.md` in it is also shown on the run page.
- the variables from `[env]` in `ci.toml`, e.g. `LLM_BASE_URL`.

Exit code `0` means passed, anything else failed. `scripts/run_benchmark.py` also writes
`meta.json` (commit, model, runner, duration, status) and `output.log` next to your files.

Try it locally before adding it to CI; this runs exactly what the GPU server runs:

```bash
uv run --no-project scripts/run_benchmark.py <name>
```

> **The repository is public.** Logs, summaries and result files of every run can be read
> by anyone. Don't print or save hostnames, IP addresses, keys or personal data.
