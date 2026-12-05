# qwen4-m1pro-bench

Reproducible local inference benchmark for **`mlx-community/Qwen4-35B-A3B-oQ3e-mtp`** on a **32 GB Apple M1 Pro** running **oMLX 0.8.5** (84 recorded requests across 3 rounds, single-file `.pyz` runner, raw SSE/memory telemetry, and automated dynamic scorers).

[English Benchmark Summary](BENCHMARK.en.md) · [中文完整实测报告](REPORT.zh.md) · [Environment](data/environment.json) · [Single-file Runner (`bench_qwen4_omlx.pyz`)](bench_qwen4_omlx.pyz)

## Headline Results (M1 Pro 32 GB · oMLX 0.8.5 · `oQ3e` + SSD PLE Offload)

| Dimension | Key Measurement | Raw Data |
|---|---|---|
| **Long context (1K–26K)** | 10/10 HTTP 200 · Cold NIAH **15/15** (5/5 exact JSON) · 26K cold TTFT **88.25 s** → warm **3.07 s** (−96.5%, `99.3%` hit) · 26K cold TG **32.78 tok/s** · Peak sampled footprint **19.98 GiB** | [data/requests.json](data/requests.json) |
| **Post-ladder short decode (cf. oMLX #5996)** | 192-tok short probe **44.62 → 39.52 tok/s** (−11.4%, `36/41` cached) without model reload; no persistent ~5× collapse | [data/requests.json](data/requests.json) |
| **Order-balanced ABBA MTP (`ON→OFF→OFF→ON`)** | Repetitive 8K lines **+22.2%** (`3.71–3.73 tok/cycle`), but **non-repetitive 8K free-form prose −6.3%** (warm-matched **−12.9%**); short tasks **+2.8% / +3.7%**; MTP off saves **~0.8 GiB** footprint with `<0.3 tok/s` run-to-run spread | [data/supplement.json](data/supplement.json) |
| **Thinking sampling @ 4,096 budget (`N=3`)** | Greedy `temp=0` **0/4** delivered code; Qwen official thinking sampler **3/6** `low` trials delivered (**2/3** `ranges` 8/8 + O(1), **1/3** `singleflight` 4/4), remaining **3/6** exhausted 4,096 reasoning tokens | [data/round1.json](data/round1.json), [data/supplement.json](data/supplement.json) |
| **Synthetic Vision + Chromium Layout** | Terminal OCR **6/6** · Chart math **9/9** · Wireframe HTML **10/10** static, Chromium headless **15/15** desktop & **14/14** narrow (scripts/network disabled) | [data/layout-check.json](data/layout-check.json) |
| **Anthropic `/v1/messages`** | Stream OK, forced & `auto` 2-tool `tool_use` → `tool_result` **5/5**, `thinking=enabled` emits `thinking` block (`signature: "omlx-reasoning"`) + `text` block + `message_stop` | [data/requests.json](data/requests.json), [data/supplement.json](data/supplement.json) |

## Reproduce on a Mac

Requires Python 3.10+ on macOS, a running oMLX 0.8.5 server, and the Qwen4 MLX checkpoint with its `tiktoken.model` vocabulary. Match the settings in [data/environment.json](data/environment.json) (`qwen4_ple_ssd_offload=true`, `mtp_enabled=true`, `memory_guard_tier=custom 23.0 GB`, `max_context_window=32768`). Quit other inference clients so per-request server log windows stay attributable.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'tiktoken>=0.14' Pillow
.venv/bin/python bench_qwen4_omlx.py --base-url http://127.0.0.1:8000 \
    --model Qwen4-35B-A3B-oQ3e-mtp --out benchmark-run
```

You can also download [bench_qwen4_omlx.pyz](bench_qwen4_omlx.pyz) and run it directly in place of `bench_qwen4_omlx.py`. `Pillow` is only imported for `vision`; `tiktoken` is only needed for `long` and `ab`.

### CLI Options

- `--api-key` / `OMLX_BENCH_TOKEN`: explicit API credential. On loopback (`127.0.0.1`, `localhost`, `::1`), if omitted, the runner checks `~/.omlx/settings.json` safely and proceeds unauthenticated if absent. Credentials are never written to output files.
- `--vocab PATH`: path to `tiktoken.model` (auto-detected from `~/.omlx/models/<model>/tiktoken.model` when omitted).
- `--log-file PATH`: custom path to oMLX `server.log` for MTP activation/stats parsing (defaults to `~/.omlx/logs/server.log` or `OMLX_BENCH_LOG`).
- `--ab-rounds N`: number of MTP A/B pairs (default `1` = `ON → OFF`; `N >= 2` uses symmetric order-balanced **ABBA** scheduling `ON → OFF → OFF → ON`).
- `--sections long,sampling,ab,vision,anthropic`: select suites to run.

### Optional Chromium Layout Check

```sh
.venv/bin/python layout_check.py benchmark-run/requests.json \
    --output benchmark-run/layout-check.json --screenshot benchmark-run/wireframe-render.png
```

## Datasets & Integrity

- [data/round1.json](data/round1.json) (22 requests): Round 1 greedy-0 baseline (coding, tool chains, reverse-engineering assistance, defensive review).
- [data/requests.json](data/requests.json) (29 requests): Round 2 1K–26K ladder, official sampling check, single-order MTP A/B, synthetic vision, and Anthropic Messages probes.
- [data/transition-attempt.json](data/transition-attempt.json) (7 diagnostic requests): Initial MTP switch attempt capturing three HTTP 409 responses during pending async unload.
- [data/supplement.json](data/supplement.json) (26 control requests): Controlled 4,096 greedy-0 `SingleFlight` baseline, `N=3` official sampling repeats, order-balanced ABBA MTP with non-repetitive 8K free-form synthesis, and Anthropic `auto` multi-tool + `thinking` SSE probes.
- Verify all files locally with `shasum -a 256 -c SHA256SUMS`.

## Execution and Safety Boundaries

- **Python dynamic grader (`cases.py`):** Model-generated code is AST-validated (strict node/attribute allowlist, numeric literal magnitude cap) and run in a fresh isolated subprocess (`python -I`, `env={}`, `RLIMIT_CPU=3s`, wall timeout). This prevents accidental credential/memory inheritance and runaway loops, though it is a language-level harness rather than an OS container or VM.
- **HTML layout checker (`layout_check.py`):** Strips HTML comments before passive markup validation and `default-src 'none'` CSP injection, launches Chromium with loopback-only DevTools (no `--remote-allow-origins=*`), blocks network requests, and disables script execution via CDP `Emulation.setScriptExecutionDisabled`.

## License

MIT — see [LICENSE](LICENSE).
