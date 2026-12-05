# Qwen4-35B-A3B oQ3e on a 32 GB M1 Pro

On a 32 GB M1 Pro running oMLX 0.8.5, a 26,134-token cold prompt took **88.25 s to first token** and decoded at **32.78 tok/s**. An immediate follow-up reused 26,129 tokens and reached first token in **3.07 s** (−96.5%). All five cold prompts recovered all three planted literal facts (15/15; 5/5 exact JSON), and all ten ladder requests returned HTTP 200. Across the full ten-request ladder, system-wide swap grew from 11.36 to 12.69 GiB (+1.33 GiB). Without reloading the model, an identical 192-output-token short probe still ran at **39.52 tok/s** immediately after the ladder (`36/41` cached) versus **44.62 tok/s** before (`0/41` cached, −11.4%).

**Host.** MacBookPro18,3 · 2021 14″ MacBook Pro · Apple M1 Pro · 10-core CPU (8P + 2E), 16-core GPU, Metal 4 · 32 GB unified memory · 200 GB/s nominal bandwidth · macOS 27.2 (26B123) · oMLX 0.8.5.

**Serving configuration.** `mlx-community/Qwen4-35B-A3B-oQ3e-mtp` (`ef6dc3d4873e`) · `qwen4_ple_ssd_offload=true` · `trust_remote_code=true` · `mtp_enabled=true` · `memory_guard_tier=custom (23.0 GB)` · `max_context_window=32768` · SSD prefix cache enabled · `iogpu.wired_limit_mb=0`. All MTP comparisons used the same checkpoint revision. Bandwidth is the hardware specification.

## Cold reads and immediate follow-ups

| Doc tokens | Cold input / cached | Cold PP | Cold TTFT s | Cold TG | Needles | Warm input / cached | Hit % | Warm TTFT s | TTFT cut | Warm TG (out tok) | Tail exact |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1000 | 1134 / 0 | 186.62 | 6.08 | 38.16 | 3/3 | 1370 / 1129 | 82.4% | 1.62 | 73.4% | 32.75 (14) | ✓ |
| 4000 | 4133 / 0 | 240.21 | 17.21 | 35.94 | 3/3 | 4326 / 4128 | 95.4% | 1.57 | 90.9% | 28.09 (14) | ✓ |
| 8000 | 8133 / 0 | 276.11 | 29.46 | 26.42 | 3/3 | 8302 / 8192 | 98.7% | 1.13 | 96.2% | 23.75 (13) | × (`{...}`) |
| 16000 | 16134 / 0 | 284.26 | 56.76 | 37.09 | 3/3 | 16393 / 16129 | 98.4% | 2.20 | 96.1% | 11.00 (15) | ✓ |
| 26000 | 26134 / 0 | 296.15 | 88.25 | 32.78 | 3/3 | 26316 / 26129 | 99.3% | 3.07 | 96.5% | 23.06 (15) | ✓ |

PP and TG are server-reported prompt and generation tokens/s. Each synthetic document embeds three independent literal values near 5%, 50% and 95%; each cold tier uses a distinct prefix. Warm follow-ups include the prior cold answer and ask for the tail value alone. Hit % divides cached tokens by the full warm prompt. On the 8K warm follow-up (`×`), the model returned `{T8000-DD484D72}`: exact literal value, failing strict format matching only because of surrounding braces. Warm follow-ups emitted only 13–15 output tokens, making their TG readings noisy (including the 16K warm 11.00 tok/s over 15 tokens).

### Memory during the five cold ladder prompts

| Cold doc tokens | Footprint before GiB | After GiB | Sampled peak GiB | Min free index % | Cold Δ system swap MiB |
|---|---|---|---|---|---|
| 1000 | 17.48 | 18.28 | 18.42 | 12 | +173.1 |
| 4000 | 18.19 | 18.30 | 19.19 | 11 | +203.6 |
| 8000 | 18.23 | 18.47 | 19.21 | 11 | +400.3 |
| 16000 | 18.38 | 18.83 | 19.45 | 11 | +42.1 |
| 26000 | 19.05 | 19.58 | 19.98 | 9 | +343.8 |

Footprint is per-process Darwin `proc_pid_rusage` physical footprint; free index (`memory_pressure -Q`) and swap are system-wide (including other host apps). Samples bracketed each request and polled every ~3 s; brief peaks and sub-3 s warm replies (0 in-flight samples) can be missed. The five cold rows sum to **+1,162.9 MiB (+1.14 GiB)** of host swap growth; including the five interleaved warm follow-ups and inter-request drift (`11,633.4 → 12,996.1 MiB`), total swap change across the ten-request ladder was **+1.33 GiB**.

## Lightning MTP: single-order baseline vs order-balanced ABBA follow-up

All MTP prompts use byte-identical request bodies per task, `temperature=0`, and `reasoning_effort=off`.

### Round 2 single-order (`ON → OFF`, warm prefix inherited from diagnostic attempt, `data/requests.json`)

| Task | On / Off out tok | On TG | Off TG | On/Off | MTP `tok/cycle` | Accepted / drafted |
|---|---|---|---|---|---|---|
| `explanation_zh` | 900 / 881 | 37.01 | 34.62 | +6.9% (1.07×) | 1.50 / 1.70 | 17/27 (63.0%); 292/427 (68.4%) |
| `python_generation` | 900 / 900 | 42.47 | 37.75 | +12.5% (1.13×) | 1.89 | 407/461 (88.3%) |
| `context_8k` (repetitive lines) | 581 / 581 | 40.23 | 35.91 | +12.0% (1.12×) | 3.96 | 127/171 (74.3%) |

In Round 2, an earlier transition attempt (`data/transition-attempt.json`) produced three HTTP 409 responses while asynchronous unload was pending; waiting for unload completion fixed reloading, and the formal rerun inherited warm prefix caches (`72`, `109`, `6,144` tokens on both sides). Because single-order `ON → OFF` runs can confound thermal/memory drift and the `context_8k` prompt asked for repetitive structured lines, a supplementary **ABBA** (`ON₁ → OFF₁ → OFF₂ → ON₂`, two reloads total) benchmark was run with an additional **non-repetitive 8K Chinese engineering review** task (`context_8k_freeform`, identical 8K document, 3/3 NIAH exact JSON on all four runs).

### Supplementary order-balanced ABBA (`ON₁ → OFF₁ → OFF₂ → ON₂`, `data/supplement.json`)

| Task | Cached / prompt tok | `ON₁` TG | `OFF₁` TG | `OFF₂` TG | `ON₂` TG | Mean ON vs OFF | Mean Δ | MTP `tok/cycle` (`ON₁` / `ON₂`) |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `explanation_zh` | 72 / 77 | 39.76 | 39.30 | 39.10 | 40.82 | 40.29 vs 39.20 | **+2.8%** | 1.56, 1.76 / 1.71, 1.72 |
| `python_generation` | 109 / 114 | 43.44 | 39.50 | 39.23 | 38.17 | 40.80 vs 39.36 | **+3.7%** | 1.93 / 1.86 |
| `context_8k` (repetitive) | 6144 / 8143 | 48.29 | 36.52 | 36.35 | 40.76 | 44.52 vs 36.44 | **+22.2%** | 3.73 / 3.71 |
| `context_8k_freeform` (non-repetitive) | 0 (`ON₁`); 6144 (others) / 8152 | 36.19 | 36.07 | 36.10 | 31.43 | 33.81 vs 36.09 | **−6.3%** | 1.71, 1.53 / 1.83, 1.47, 1.36, 1.73 |

Key ABBA observations:
- **Repetitive vs free-form 8K diverges sharply.** MTP delivers **+22.2%** (`3.71–3.73 tok/cycle`, `90.3%–91.8%` accept) on repetitive structured output, but drops to **−6.3% mean** (and **−12.9%**, `31.43` vs `36.09 tok/s`, on warm-cache-matched `ON₂` vs `OFF₁/OFF₂`) on non-repetitive 8K synthesis, where draft acceptance fell to `53.7%–77.5%` and triggered repeated MTP parking/reactivation cycles.
- **Short-prompt gains shrink under ABBA and show higher variance with MTP on.** Across `OFF₁` and `OFF₂`, MTP-off decode speed varied by `<0.3 tok/s` on every task (`39.30/39.10`, `39.50/39.23`, `36.52/36.35`, `36.07/36.10`). MTP-on showed multi-tok/s swings (`43.44 → 38.17` on Python, `48.29 → 40.76` on 8K).
- **Memory & warm 8K TTFT trade-off.** Disabling MTP reduced per-process footprint by ~0.8 GiB (`16.95–17.69 GiB`, peak `18.62 GiB` vs `17.42–18.71 GiB`, peak `19.44 GiB` with MTP on) and yielded faster warm 8K TTFT (`6.83–7.77 s` off vs `8.48–10.23 s` on at `6,144` cached tokens). All OFF server logs confirmed zero MTP activation, and final `mtp_restored_verification` confirmed `mtp_enabled=true` restoration.

## Additional controlled findings (`data/supplement.json`)

- **Official thinking sampling vs greedy-0 at equal `max_tokens=4096` (`N=3` stochastic check):** At `temperature=0` and `max_tokens=4096`, both `ranges` (Round 1) and `singleflight` (supplement) failed **0/4** across `low` and `high` (all four exhausted 4,096 tokens without delivering a working fix). Switching to Qwen's official thinking sampler (`temperature=1.0, top_p=0.95, top_k=20, min_p=0`) enabled working code delivery in **3/6** `low` trials combined across Round 2 and supplement (**2/3** on `ranges`, both 8/8 dynamic tests with static O(1) no-input-slice verified; **1/3** on `singleflight`, 4/4 dynamic tests), while the remaining **3/6** `low` trials still spent all 4,096 tokens on reasoning with zero visible answer (`finish=length`). Official sampling restores non-zero pass probability over greedy-0, not reliable single-shot delivery under a 4,096 budget.
- **Anthropic `/v1/messages` compatibility:** Beyond Round 2's forced `tool_choice` flow, supplementary probes confirmed autonomous 2-tool selection (`tool_choice={"type":"auto"}` selected `lookup_build` over `list_deployments`, real server ID `call_150920c6`, `stop_reason="tool_use"`, `tool_result` follow-up 5/5) and `thinking={"type":"enabled","budget_tokens":512}` streaming (`thinking` block with placeholder `signature: "omlx-reasoning"` + `thinking_delta`, followed by `text` block `text_delta` returning exact `"23"` and `message_stop`). Full Claude Code agent sessions were not exercised.

## Relation to issue #5996

The reported M2 Max case used an `oQ4e` fp16 build with ~23 GB active memory and described a persistent short-prompt decode drop from ~55 to ~12 tok/s after long inputs. On this M1 Pro / `oQ3e` configuration, the identical 192-output-token short probe went from **44.62 before to 39.52 tok/s after** the 1K–26K ladder without reloading (−11.4%, with `36/41` cached tokens on the post-ladder probe). Cold 26K decode remained 32.78 tok/s; the single 11.00 tok/s reading on `long-16k-hot` covered only 15 output tokens and did not persist. Hardware, quantization/active footprint (`17.5–20.0 GiB` vs ~23 GB), custom guard ceiling (`23.0 GB` config cap ≠ measured active memory), baseline swap, and workload all differ across machines; these numbers establish a 32 GB operating point, not a root-cause isolation or fix. [oMLX issue #5996](https://github.com/jundot/omlx/issues/5996)
