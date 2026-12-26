# Benchmarks

| Folder / file | Content                                                    |
|---------------|------------------------------------------------------------|
| `suites/`     | Benchmark definitions: `perf`, `quality`, `extraction`     |
| `datasets/`   | Test documents (txt, pdf, …) with ground truth             |
| `results/`    | Run output (JSON/JSONL) — gitignored, never commit         |
| `ci.toml`     | Which benchmarks GitHub Actions runs on the GPU server     |
| [`prompt-injection/`](prompt-injection/README.md) | Whether `daten-test` reveals a confidential file. Runs on the Hermes host via its own runner. |

Rules for suites, results and datasets: see [AGENTS.md](../AGENTS.md#benchmarks).

## Automated runs (GitHub Actions)

The workflow [`.github/workflows/benchmarks.yml`](../.github/workflows/benchmarks.yml)
runs every benchmark listed in [`ci.toml`](ci.toml) on the self-hosted runners: every
night at 02:00 UTC, or when started by hand. Benchmarks with `runner = "gpu"` (the
default) run on the GPU server; entries with `runner = "hermes"` run on the Hermes host.
The benchmarks run one after another; each one shows up as its own job with a ✅ or ❌,
a short summary and its result files.

How it works:

```
plan job (GitHub cloud)            run job, once per gpu benchmark (GPU server)     report job (GitHub cloud)
reads benchmarks/ci.toml   ──────► run-hermes job, once per hermes benchmark  ──────► scripts/build_report.py
-> matrix with name + runner         (Hermes host)                                  -> adds the run to history.json
                                                                                     -> rebuilds the status page
                                                                                     -> pushes both to gh-pages
```

**Status page:** <https://moglerdev.github.io/msi_tp_2627_open_claw/>, with one tile per
suite in each main run. Click a suite to compare every configuration that has run; click
a row for its metrics, history, and failed testcases. Failed-case details are fetched from
separate `details/<run_id>/<job>.json` files; `history.json` stores summaries only. It is
public.
The `report` job only fills the `gh-pages` branch; serving it needs GitHub Pages switched on
once (*Settings → Pages → Deploy from a branch → `gh-pages`, `/ (root)`*, or
`gh api -X POST repos/<owner>/<repo>/pages -f 'source[branch]=gh-pages' -f 'source[path]=/'`).
Without that the address shows GitHub's 404 page although the branch is complete.

The runner on the GPU server is set up once, see
[`infra/github-runner/README.md`](../infra/github-runner/README.md). The Hermes runner
and its wrapper script are described in
[`infra/hermes/README.md`](../infra/hermes/README.md).

### Common changes

| I want to … | Do this |
|---|---|
| add a benchmark | copy a `[[benchmark]]` block in `ci.toml`, change `name` and `command` |
| run a benchmark on the Hermes host | set `runner = "hermes"` in its block; the job calls `/usr/local/bin/hermes-injection-test` through sudo (setup: [`infra/hermes/README.md`](../infra/hermes/README.md)) |
| compare model/settings variants | add `[[benchmark.variant]]` blocks; each threshold becomes a separate matrix job |
| turn a benchmark off | `enabled = false` in its block |
| give it more time | `timeout_minutes = 90` in its block |
| change the LLM endpoint | `LLM_BASE_URL` under `[env]` in `ci.toml` |
| use another service on the GPU server | forward its port into the runner container first ([runner setup, 2.1](../infra/github-runner/README.md#21-on-the-gpu-server-as-an-admin)); the PII service variant needs port 9111 |
| change when it runs | `cron` in `.github/workflows/benchmarks.yml` (UTC, see [crontab.guru](https://crontab.guru)) |
| change which merges to `main` start a run | `paths` under `push:` in the workflow (now: `benchmarks/`, `apps/`, `packages/`, both benchmark scripts, the Hermes wrapper script, the workflow) |
| pass a secret (API key, …) | create it under *Settings → Secrets and variables → Actions*, then add one line to `env:` of the *Run benchmark* step |
| run one benchmark now | *Actions → Benchmarks → Run workflow*, type a suite name (all variants) or generated job name; empty = all enabled |
| see results | open the run, click the benchmark job: summary on top, files under *Artifacts* |
| see the trend over time | the [status page](https://moglerdev.github.io/msi_tp_2627_open_claw/) |
| get a chart for a number | write it to `$RESULT_DIR/metrics.json`, see below |
| change the status page (title, labels, colours) | `CONFIG` and `<style>` at the top of [`report/index.html`](report/index.html) |
| remove a broken run from the page | delete its entry in `history.json` in the `gh-pages` branch; the next run rebuilds the page |

Every change to `ci.toml` or the workflow goes through a normal PR. Check `ci.toml`
before pushing:

```bash
uv run --no-project scripts/run_benchmark.py --list
```

### Writing a benchmark for CI

A benchmark is any shell command. It runs from the repository root and gets:

- `RESULT_DIR`: write your result files here (JSON, Markdown, …). Everything in it is
  uploaded. Two names are special:
  - `summary.md` is shown on the run page.
  - `metrics.json` holds the numbers for the status page, one chart each:
    ```json
    {"decode_tok_s": 22.7, "ttft_s": 0.41, "recall_pct": 89.5}
    ```
    Names: letters, digits, `_ . -`. Values: plain numbers. A name ending in `_pct` is
    shown as "(%)", one ending in `_s` as "(s)". Only runs that passed are charted.
- the variables from `[env]` in `ci.toml`, e.g. `LLM_BASE_URL`.

Exit code `0` means passed, anything else failed. `scripts/run_benchmark.py` also writes
`meta.json` (suite, model, backend, settings, test-case hash, commit, runner, duration,
status) and `output.log` next to your files. A benchmark may write
`$RESULT_DIR/meta_extra.json` with `{"model": "...", "settings": {...}}`;
`run_benchmark.py` merges only those two fields into `meta.json`. For PII variants,
`model` identifies the PII detector rather than `LLM_MODEL`. CI runs the `service` backend
and the local `gliner2`/`gliner` models; `run_local.py` starts local models on a free
loopback port, so they need no host service or forwarded port. Adding a model requires
only another variant block in `benchmarks/ci.toml` (plus a label mapping in
`benchmarks/pseudonymization/pii-local.py` if the model uses different label names).
The run page lists the metrics it found and warns about entries it had to ignore.
`benchmarks/pseudonymization/metrics.py` shows how to turn an existing result file into
`metrics.json`.

For the pseudonymization benchmark, leaks and false alarms are recorded as benchmark
results but do not fail the GitHub job. The job fails only when a test encounters an
execution error, such as a failed service request. The prompt-injection benchmark works
the same way: leaks are results, and only execution errors fail the job.

Try it locally before adding it to CI; this runs exactly what the GPU server runs:

```bash
uv run --no-project scripts/run_benchmark.py <name>
```

> **The repository is public.** Logs, summaries, result files and the status page can be
> read by anyone. Don't print or save hostnames, IP addresses, keys or personal data.
