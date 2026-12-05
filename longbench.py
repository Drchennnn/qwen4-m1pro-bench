"""Deterministic long-context and NIAH cases for the oMLX benchmark.

The corpus is synthetic, generated locally, and contains no user files.  This
module makes no HTTP calls.  ``ladder(api)`` uses the main runner's serial
``chat`` and ``note`` interface so request and memory metrics stay centralized.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Iterable


TARGETS = (1_000, 4_000, 8_000, 16_000, 26_000)
DEFAULT_VOCAB = Path(os.getenv("OMLX_BENCH_VOCAB", str(Path.home() / ".omlx/models/Qwen4-35B-A3B-oQ3e-mtp/tiktoken.model")))


def resolve_vocab(vocab_path: str | Path | None = None) -> Path:
    if vocab_path is not None:
        return Path(vocab_path).expanduser()
    env_vocab = os.getenv("OMLX_BENCH_VOCAB")
    if env_vocab:
        return Path(env_vocab).expanduser()
    return DEFAULT_VOCAB
_PATTERN = (
    r"(?i:'s|'t|'re|'ve|'m|'ll|'d)"
    r"|[^\r\n\p{L}\p{N}]?[\p{L}\p{M}]+"
    r"|\p{N}| ?[^\s\p{L}\p{M}\p{N}]+[\r\n]*"
    r"|\s*[\r\n]+|\s+(?!\S)|\s+"
)


@dataclass(frozen=True)
class LongCase:
    target_tokens: int
    document_tokens: int
    document_sha256: str
    fact_token_positions: dict[str, int]
    messages: list[dict[str, str]]
    facts: dict[str, str]


class QwenTextCounter:
    """Count plain text with the exact Qwen4 BPE vocabulary."""

    def __init__(self, vocab_path: str | Path | None = None) -> None:
        try:
            import tiktoken
            from tiktoken.load import load_tiktoken_bpe
        except ImportError as exc:
            raise RuntimeError(
                "long-context calibration requires tiktoken>=0.14"
            ) from exc
        path = resolve_vocab(vocab_path)
        if not path.is_file():
            raise FileNotFoundError(
                f"Qwen vocabulary not found: {path}. Pass --vocab PATH_TO_TIKTOKEN_MODEL."
            )
        ranks = load_tiktoken_bpe(str(path))
        self._encoding = tiktoken.Encoding(
            name="qwen4-benchmark",
            pat_str=_PATTERN,
            mergeable_ranks=ranks,
            special_tokens={},
        )

    def encode(self, text: str) -> list[int]:
        return self._encoding.encode(text, disallowed_special=())

    def decode(self, token_ids: Iterable[int]) -> str:
        return self._encoding.decode(list(token_ids))

    def count(self, text: str) -> int:
        return len(self.encode(text))


def _paragraph(i: int) -> str:
    """Produce a unique, realistic prose, code, config, log, or query block."""

    port = 9_100 + i % 700
    timeout = 40 + i % 83
    batch = 16 + i % 49
    digest = hashlib.sha256(f"section-{i}".encode()).hexdigest()[:12]
    variants = (
        f"### Topology {i}\nGateway gw-{i:05d} forwards port {port} to worker-{i % 37:02d}. "
        f"The deadline is {timeout} ms and retry budget is {i % 5 + 1}. Queue age must be "
        "checked before raising concurrency because throughput can hide tail latency.\n",
        f"```python\nasync def load_page_{i}(store, key):\n"
        f"    value = await store.read(key, timeout={timeout / 1000:.3f})\n"
        "    if value is None:\n        raise LookupError(key)\n"
        f"    return value[:{batch}]\n```\nThe slice is a presentation limit.\n",
        f"#### Storage experiment {i}\nA {batch}-item batch produced checksum `{digest}`. "
        f"Compaction started at segment {i % 23} and retained {70 + i % 29}% of indexed "
        "records. Cold and restored-prefix timings are reported separately.\n",
        f"```yaml\nprobe_{i}:\n  endpoint: /v2/check/{i}\n  timeout_ms: {timeout}\n"
        f"  max_inflight: {batch}\n  digest: {digest}\n```\n",
        f"Migration {i} adds index `event_{i % 31}_ts`. The planner estimated "
        f"{1_000 + i * 7} rows and the sampled run read {800 + i * 5}. A rollback "
        "removes only the new index.\n",
        f"```sql\nSELECT tenant_id, count(*) AS n_{i} FROM event_log\n"
        f"WHERE sequence_no >= {i * 100}\nGROUP BY tenant_id HAVING count(*) > {batch};\n```\n",
        f"Trace {i}: `fetch.start` at +{i % 97} ms, `decode.ready` at "
        f"+{100 + i % 211} ms, and `commit.done` at +{300 + i % 503} ms. "
        f"The correlation ID is {digest}.\n",
        f"Cache namespace ns-{i:04d} separates hot, restored, and newly computed blocks. "
        f"Its watermark is {batch * 8} MiB. Eviction uses access time then sequence.\n",
        f"```text\n2026-12-05T08:{i % 60:02d}:11Z level=INFO component=scheduler "
        f"batch={batch} queue={i % 13} ref={digest}\n"
        f"2026-12-05T08:{i % 60:02d}:12Z level=INFO component=worker "
        f"processed={batch - 1} deferred=1\n```\n",
        f"Protocol record {i} has a 12-byte header and {batch}-entry directory. Readers "
        f"reject offsets beyond {4_096 + i} bytes before destination allocation.\n",
        f"```rust\nfn window_{i}(items: &[u32]) -> Option<u32> {{\n"
        f"    items.get({i % 7}).copied().map(|v| v ^ 0x{i % 255:02x})\n}}\n```\n"
        "The bounds check occurs before transformation.\n",
        f"Release checklist {i} records deterministic input, the model ID, and separate "
        f"prompt/decode timing. Artifact `{digest}` is synthetic and credential-free.\n",
    )
    return variants[i % len(variants)]


def _filler(counter: QwenTextCounter, minimum_tokens: int) -> list[int]:
    chunks: list[str] = []
    start = 0
    while True:
        chunks.extend(_paragraph(i) for i in range(start, start + 24))
        start += 24
        tokens = counter.encode("\n".join(chunks))
        if len(tokens) >= minimum_tokens:
            return tokens


def _facts(target: int) -> dict[str, str]:
    value = hashlib.sha256(f"qwen4-niah-{target}".encode()).hexdigest().upper()
    return {
        "HEAD": f"H{target}-{value[:8]}",
        "MIDDLE": f"M{target}-{value[8:16]}",
        "TAIL": f"T{target}-{value[16:24]}",
    }


def build_case(
    target_tokens: int,
    *,
    vocab_path: str | Path | None = None,
) -> LongCase:
    """Build a calibrated document with needles near 5%, 50%, and 95%."""

    if target_tokens < 600:
        raise ValueError("target_tokens must be at least 600")
    counter = QwenTextCounter(vocab_path)
    facts = _facts(target_tokens)
    markers = {
        key: f"\n[AUDIT FACT {key}] exact value = {value}\n"
        for key, value in facts.items()
    }
    body_budget = target_tokens - sum(counter.count(v) for v in markers.values())
    source = _filler(counter, body_budget + 96)
    lengths = (
        round(body_budget * 0.05),
        round(body_budget * 0.45),
        round(body_budget * 0.45),
    )
    lengths = (*lengths, body_budget - sum(lengths))
    pieces: list[str] = []
    offset = 0
    for index, length in enumerate(lengths):
        pieces.append(counter.decode(source[offset : offset + length]))
        offset += length
        if index == 0:
            pieces.append(markers["HEAD"])
        elif index == 1:
            pieces.append(markers["MIDDLE"])
        elif index == 2:
            pieces.append(markers["TAIL"])
    document = "".join(pieces)

    # BPE boundary merges shift totals slightly.  Adjust the final filler only.
    while counter.count(document) < target_tokens:
        document += "\nAppendix token calibration record."
    if counter.count(document) > target_tokens:
        document = counter.decode(counter.encode(document)[:target_tokens])
    for value in facts.values():
        if document.count(value) != 1:
            raise AssertionError(f"needle lost or duplicated: {value}")

    question = (
        "Read the synthetic technical record. Return one compact JSON object with "
        "exactly the keys HEAD, MIDDLE, and TAIL. Copy each value verbatim from its "
        "[AUDIT FACT ...] line. After the JSON, write exactly six short numbered "
        "sentences stating where each value appeared. Do not infer values.\n\n"
        f"<TECHNICAL_RECORD>\n{document}\n</TECHNICAL_RECORD>"
    )
    messages = [
        {"role": "system", "content": "Extract exact values from synthetic records."},
        {"role": "user", "content": question},
    ]
    return LongCase(
        target_tokens=target_tokens,
        document_tokens=counter.count(document),
        document_sha256=hashlib.sha256(document.encode()).hexdigest(),
        fact_token_positions={
            key: counter.count(document[: document.index(value)])
            for key, value in facts.items()
        },
        messages=messages,
        facts=facts,
    )


def grade_facts(answer: str, facts: dict[str, str]) -> dict[str, Any]:
    hits = {key: answer.count(value) >= 1 for key, value in facts.items()}
    parsed: Any = None
    match = re.search(r"\{[^{}]*\}", answer, flags=re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return {
        "fact_hits": hits,
        "niah_hits": sum(hits.values()),
        "niah_total": len(facts),
        "niah_score": sum(hits.values()) / len(facts),
        "exact_json": isinstance(parsed, dict) and parsed == facts,
    }


def _failed(row: dict[str, Any]) -> bool:
    if row.get("status") not in (None, "ok", "success", 200):
        return True
    error = str(row.get("error") or "").lower()
    return bool(error) or not isinstance(row.get("usage"), dict) or not row["usage"]


def _case_note(api: Any, case: LongCase, phase: str) -> dict[str, Any]:
    return {
        "run_id": str(getattr(api, "run_id", "")),
        "target_tokens": case.target_tokens,
        "document_tokens": case.document_tokens,
        "document_sha256": case.document_sha256,
        "fact_token_positions": case.fact_token_positions,
        "cache_phase": phase,
    }


def ladder(
    api: Any,
    *,
    targets: Iterable[int] = TARGETS,
    vocab_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Run a cold read and immediate same-prefix follow-up at each size."""

    rows: list[dict[str, Any]] = []
    for target in targets:
        case = build_case(int(target), vocab_path=vocab_path)
        # A unique first-token salt prevents a previous run or a smaller rung's
        # shared synthetic prefix from being mistaken for this rung's cold read.
        # The same salted messages are reused verbatim by the immediate follow-up.
        salt = f"[run={getattr(api, 'run_id', '')};rung={target}] "
        cold_messages = [
            {"role": "system", "content": salt + case.messages[0]["content"]},
            case.messages[1],
        ]
        cold = api.chat(
            f"long-{target // 1000}k-cold",
            cold_messages,
            effort="off",
            max_tokens=384,
            temperature=0,
        )
        rows.append(cold)
        if _failed(cold):
            api.note(cold, {
                **_case_note(api, case, "cold"),
                "aborted_larger_cases": True,
            })
            break
        api.note(cold, {
            **_case_note(api, case, "cold"),
            **grade_facts(str(cold.get("answer", "")), case.facts),
        })

        hot_messages = [
            *cold_messages,
            {"role": "assistant", "content": str(cold.get("answer", ""))},
            {"role": "user", "content": "Return only the exact TAIL audit value."},
        ]
        hot = api.chat(
            f"long-{target // 1000}k-hot",
            hot_messages,
            effort="off",
            max_tokens=64,
            temperature=0,
        )
        rows.append(hot)
        if _failed(hot):
            api.note(hot, {
                **_case_note(api, case, "hot_followup"),
                "aborted_larger_cases": True,
            })
            break
        usage = hot["usage"]
        cold_usage = cold["usage"]
        cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        cold_ttft = cold_usage.get("time_to_first_token")
        hot_ttft = usage.get("time_to_first_token")
        reduction = None
        if isinstance(cold_ttft, (int, float)) and cold_ttft > 0 and isinstance(hot_ttft, (int, float)):
            reduction = 1 - hot_ttft / cold_ttft
        answer = str(hot.get("answer", "")).strip().strip("`\"' ")
        api.note(hot, {
            **_case_note(api, case, "hot_followup"),
            "tail_expected": case.facts["TAIL"],
            "tail_exact": answer == case.facts["TAIL"],
            "cached_tokens": cached,
            "cache_hit_rate": cached / prompt_tokens if prompt_tokens else None,
            "ttft_reduction": reduction,
        })
    return rows


def eight_k_messages(
    *, vocab_path: str | Path | None = None
) -> list[dict[str, str]]:
    """Return the fixed 8K context used by the MTP A/B decode task."""

    case = build_case(8_000, vocab_path=vocab_path)
    return [
        case.messages[0],
        {
            "role": "user",
            "content": case.messages[1]["content"] + "\n\n" + (
                "Write exactly 12 numbered lines. Repeat the three audit values in "
                "HEAD, MIDDLE, TAIL order on every line, separated by ` | `."
            ),
        },
    ]


def eight_k_freeform_messages(
    *, vocab_path: str | Path | None = None
) -> list[dict[str, str]]:
    """Return an 8K context with a non-repetitive technical synthesis task."""

    case = build_case(8_000, vocab_path=vocab_path)
    marker = "<TECHNICAL_RECORD>\n"
    record_tail = case.messages[1]["content"].split(marker, 1)[1]
    return [
        {"role": "system", "content": "Analyze synthetic operational records concisely and accurately."},
        {
            "role": "user",
            "content": (
                "Read the synthetic technical record below. First report the exact HEAD, MIDDLE, "
                "and TAIL audit values in one compact JSON object. Then write a non-repetitive "
                "500-word Chinese engineering review covering: (1) gateway timeout/retry patterns, "
                "(2) cache eviction and compaction risks, (3) SQL/Rust/Python defensive checks "
                "seen across the snippets, and (4) three concrete reliability recommendations. "
                "Do not repeat lines or use boilerplate templates.\n\n"
                + marker
                + record_tail
            ),
        },
    ]


__all__ = [
    "DEFAULT_VOCAB", "LongCase", "QwenTextCounter", "TARGETS",
    "build_case", "eight_k_freeform_messages", "eight_k_messages",
    "grade_facts", "ladder", "resolve_vocab",
]
