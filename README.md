# Hermes — MSI Team Project WS 2026/27

[![Benchmarks](https://github.com/moglerdev/msi_tp_2627_open_claw/actions/workflows/benchmarks.yml/badge.svg)](https://moglerdev.github.io/msi_tp_2627_open_claw/)

Running the Hermes agent against a self-hosted LLM (vLLM) and benchmarking
performance, answer quality and document extraction.

## Setup

```bash
git lfs install
uv sync --all-packages
cp .env.example .env   # fill in values
```

## Layout

- `apps/` — runnable applications
- `packages/` — shared libraries
- `benchmarks/` — suites, datasets (txt, pdf, …) and results
- `scripts/` — dev/ops helpers
- `infra/` — server configs (vLLM, Hermes, systemd)
- `docs/` — notes and reports

## Docs

- [GPU server](docs/gpu-server.md) — hardware, memory split, services, tuning rules
- [llama.cpp on gfx1151](docs/llama-cpp-on-gfx1151.md) — benchmarks, MTP, KV cache, ROCm pitfalls
- [Inkling 2 Mini](docs/inkling-2-mini.md) — setup, DSpark drafter, measurements
- [Hermes deployment notes](docs/hermes-profiles.md) — profiles, model wiring, pitfalls
- [Pseudonymization proxy](docs/pseudonymization-proxy.md) — keeping PII away from external LLMs
- [llama-server start scripts](infra/llama-server/README.md)
- [Automated benchmarks](benchmarks/README.md#automated-runs-github-actions) — nightly GitHub Actions runs on the GPU server, [status page](https://moglerdev.github.io/msi_tp_2627_open_claw/), [runner setup](infra/github-runner/README.md)
- [Pseudonymization proxy source](apps/pseudonymization-proxy/), [RAG service](apps/rag-service/SETUP.md), [benchmark](benchmarks/pseudonymization/README.md)

Conventions for humans and AI agents: [AGENTS.md](AGENTS.md).
