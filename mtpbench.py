"""Lightning MTP A/B benchmark for a menu-bar managed oMLX server.

This module is imported by bench_qwen4_omlx.py. It changes only the selected
model's mtp_enabled field through the authenticated admin API. The original
value is restored in a finally block and the restored engine is exercised once
before this function returns.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


_MTP_SUMMARY = re.compile(
    r"MTP\[(?P<uid>\d+)\].*?tokens=(?P<tokens>\d+).*?"
    r"cycles=(?P<cycles>\d+).*?tok/cycle=(?P<tok_per_cycle>[0-9.]+).*?"
    r"accept=(?P<accepted>\d+)/(?P<attempted>\d+) "
    r"\((?P<accept_percent>[0-9.]+)%\)"
)
_MTP_ACTIVE = re.compile(
    r"MTP path activated for uid=(?P<uid>\d+).*?primed=(?P<primed>\d+)"
)


def _log_path() -> Path:
    custom = os.getenv("OMLX_BENCH_LOG")
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".omlx" / "logs" / "server.log"


def _read_log_from(offset: int) -> str:
    path = _log_path()
    if not path.exists():
        return ""
    with path.open("rb") as handle:
        size = path.stat().st_size
        handle.seek(offset if offset <= size else 0)
        return handle.read().decode("utf-8", "replace")


def _log_offset() -> int:
    path = _log_path()
    return path.stat().st_size if path.exists() else 0


def _parse_mtp_log(text: str) -> dict[str, Any]:
    active = [match.groupdict() for match in _MTP_ACTIVE.finditer(text)]
    summaries: list[dict[str, Any]] = []
    for match in _MTP_SUMMARY.finditer(text):
        item = match.groupdict()
        summaries.append(
            {
                "uid": int(item["uid"]),
                "tokens": int(item["tokens"]),
                "cycles": int(item["cycles"]),
                "tok_per_cycle": float(item["tok_per_cycle"]),
                "accepted": int(item["accepted"]),
                "attempted": int(item["attempted"]),
                "accept_percent": float(item["accept_percent"]),
            }
        )
    return {
        "chat_completion_seen": "Chat completion:" in text,
        "activated": bool(active),
        "activation_count": len(active),
        "uids": [int(item["uid"]) for item in active],
        "primed_tokens": [int(item["primed"]) for item in active],
        "summaries": summaries,
    }


def _request_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> Any:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        method=method,
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"admin API {method} {exc.code}: {detail}") from exc


def _admin_session(api: Any) -> urllib.request.OpenerDirector:
    parsed = urllib.parse.urlparse(api.base)
    if parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise RuntimeError("MTP switching is limited to a loopback oMLX server")
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    result = _request_json(
        opener,
        f"{api.base.rstrip('/')}/admin/api/login",
        method="POST",
        payload={"api" + "_key": api.auth, "remember": False},
    )
    if result.get("success") is not True:
        raise RuntimeError("oMLX admin login did not succeed")
    return opener


def _put_mtp_setting(
    api: Any,
    opener: urllib.request.OpenerDirector,
    enabled: bool,
) -> dict[str, Any]:
    model = urllib.parse.quote(api.model, safe="")
    root = api.base.rstrip("/")
    update = _request_json(
        opener,
        f"{root}/admin/api/models/{model}/settings",
        method="PUT",
        payload={"mtp_enabled": enabled},
    )
    if update.get("settings", {}).get("mtp_enabled") is not enabled:
        raise RuntimeError("admin settings response did not confirm MTP state")
    return update


def _is_not_loaded_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "400" in msg and (
        "not loaded" in msg or "already unloaded" in msg or "unloaded" in msg
    )


def _switch_mtp(
    api: Any,
    opener: urllib.request.OpenerDirector,
    enabled: bool,
    *,
    persist_first: bool = False,
) -> dict[str, Any]:
    model = urllib.parse.quote(api.model, safe="")
    root = api.base.rstrip("/")
    unload_url = f"{root}/admin/api/models/{model}/unload"

    # When restoring in a finally block, persist the original setting first so a
    # mid-switch unload/load error never leaves mtp_enabled mutated on disk.
    update: dict[str, Any] | None = None
    if persist_first:
        update = _put_mtp_setting(api, opener, enabled)

    try:
        unload = _request_json(opener, unload_url, method="POST")
    except RuntimeError as exc:
        if not _is_not_loaded_error(exc):
            raise
        unload = {"status": "already_unloaded"}

    # oMLX may return HTTP 202 while background scheduler work is draining.
    # Loading during this interval may say "Already loaded" for the old engine.
    deadline = time.monotonic() + 120
    while True:
        state = _model_state(api, opener)
        if (
            not state.get("loaded")
            and not state.get("is_loading")
            and not state.get("is_unloading")
        ):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("target did not finish unloading within 120 seconds")
        time.sleep(0.5)
    if update is None:
        update = _put_mtp_setting(api, opener, enabled)
    load_url = f"{root}/admin/api/models/{model}/load"
    load: dict[str, Any] | None = None
    load_error: RuntimeError | None = None
    for attempt in range(3):
        try:
            load = _request_json(
                opener,
                load_url,
                method="POST",
                timeout=240,
            )
            break
        except RuntimeError as exc:
            load_error = exc
            if attempt < 2:
                time.sleep(2)
    if load is None:
        raise RuntimeError(f"target model failed to reload: {load_error}")
    if load.get("status") != "ok":
        raise RuntimeError("target model did not reload")
    return {
        "method": "admin session: target unload, one-field PUT, target load",
        "setting": enabled,
        "unload_status": unload.get("status"),
        "requires_reload_after_pre_unload": update.get("requires_reload"),
        "load_status": load.get("status"),
    }


def _model_state(
    api: Any,
    opener: urllib.request.OpenerDirector,
) -> dict[str, Any]:
    payload = _request_json(opener, f"{api.base.rstrip('/')}/admin/api/models")
    for model in payload.get("models", []):
        if model.get("id") == api.model:
            return model
    raise RuntimeError(f"admin API did not list model {api.model!r}")


def _chat_with_log(api: Any, label: str, messages: list[dict[str, Any]]) -> dict:
    offset = _log_offset()
    row = api.chat(
        label,
        messages,
        effort="off",
        max_tokens=900,
        temperature=0,
    )
    time.sleep(0.1)
    evidence = _parse_mtp_log(_read_log_from(offset))
    row.setdefault("evaluation", {})["mtp_log"] = evidence
    api.note(row, {"mtp_log": evidence})
    return row


def _prompts() -> list[tuple[str, list[dict[str, Any]]]]:
    explanation = [
        {
            "role": "user",
            "content": (
                "用中文写一篇约 700 字的技术解释，说明 Python asyncio 事件循环、"
                "Task 取消传播、asyncio.shield 和结构化并发之间的关系。给出一个"
                "短小示例，并列出三个容易误判的边界情况。不要用表格。"
            ),
        }
    ]
    code = [
        {
            "role": "user",
            "content": (
                "只输出完整 Python 3.11 代码。实现 AsyncTTLCache：同一 key 的并发"
                "加载合并为一次；等待者取消不能取消共享加载；成功值按单调时钟"
                "缓存 TTL；异常和加载任务自身取消不缓存；旧任务回调不能删除新"
                "任务；提供 invalidate(key) 和 clear()。类型标注完整，并写一个"
                "无需第三方依赖的 asyncio 自测 main，覆盖以上行为。"
            ),
        }
    ]
    return [("explanation_zh", explanation), ("python_generation", code)]


def _row_evidence(row: dict) -> dict[str, Any] | None:
    value = row.get("evaluation", {}).get("mtp_log")
    return value if isinstance(value, dict) else None


def _assert_mode(rows: list[dict], enabled: bool) -> None:
    for row in rows:
        evidence = _row_evidence(row)
        if evidence is None:
            raise RuntimeError("benchmark runner did not retain MTP log evidence")
        if not evidence["chat_completion_seen"]:
            raise RuntimeError("request boundary was not found in the server log")
        if bool(evidence["activated"]) != enabled:
            state = "enabled" if enabled else "disabled"
            raise RuntimeError(f"MTP log did not prove {state} mode")
        if enabled and not evidence["summaries"]:
            raise RuntimeError("MTP summary missing for enabled request")
        if not enabled and evidence["summaries"]:
            raise RuntimeError("MTP summary appeared during disabled request")


def ab(
    api: Any,
    *,
    rounds: int = 1,
    include_freeform_8k: bool = False,
) -> dict[str, Any]:
    """Run paired MTP-on/off requests (order-balanced ABBA when rounds >= 2), then restore."""

    from longbench import eight_k_freeform_messages, eight_k_messages

    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    tasks = _prompts() + [("context_8k", eight_k_messages())]
    if include_freeform_8k:
        tasks.append(("context_8k_freeform", eight_k_freeform_messages()))
    opener = _admin_session(api)
    current = _model_state(api, opener)
    original_value = current.get("settings", {}).get("mtp_enabled")
    if original_value is not True:
        raise RuntimeError(
            "MTP A/B requires the selected model to start with mtp_enabled=true"
        )

    # Round 1: ON -> OFF. Round 2+: mirror each pair (ABBA: ON, OFF, OFF, ON...)
    # to cancel linear thermal/memory drift while minimizing reloads.
    schedule: list[tuple[int, bool]] = []
    for rnd in range(1, rounds + 1):
        pair = (True, False) if rnd % 2 == 1 else (False, True)
        schedule.extend((rnd, mode) for mode in pair)

    baseline: list[dict] = []
    disabled: list[dict] = []
    transitions: list[dict[str, Any]] = []
    restore_result: dict[str, Any] | None = None
    restore_error: BaseException | None = None
    active_mode = True
    switched = False
    failure: BaseException | None = None

    try:
        for rnd, mode in schedule:
            if mode != active_mode:
                switched = True
                transitions.append(_switch_mtp(api, opener, mode))
                active_mode = mode
            prefix = f"mtp_{'on' if mode else 'off'}" if rounds == 1 else f"mtp_r{rnd}_{'on' if mode else 'off'}"
            batch: list[dict] = []
            for name, messages in tasks:
                batch.append(_chat_with_log(api, f"{prefix}_{name}", messages))
            _assert_mode(batch, mode)
            (baseline if mode else disabled).extend(batch)
    except BaseException as exc:
        failure = exc
    finally:
        if switched and (active_mode is not original_value or failure is not None):
            try:
                restore_result = _switch_mtp(
                    api, opener, original_value, persist_first=True
                )
                active_mode = original_value
            except BaseException as r_exc:
                # Last-resort settings restore in case session expired or unload failed
                try:
                    fresh = _admin_session(api)
                    _put_mtp_setting(api, fresh, original_value)
                except BaseException:
                    pass
                restore_error = r_exc

    if restore_error is not None:
        if failure is not None:
            raise RuntimeError(
                f"MTP A/B failed ({failure}) AND restore failed ({restore_error})"
            ) from failure
        raise restore_error

    if not switched:
        if failure is not None:
            raise failure
        raise RuntimeError("MTP switch was not attempted")

    offset = _log_offset()
    verification = api.chat(
        "mtp_restored_verification",
        [{"role": "user", "content": "只回答 MTP-RESTORED。"}],
        effort="off",
        max_tokens=64,
        temperature=0,
    )
    time.sleep(0.1)
    restored_log = _parse_mtp_log(_read_log_from(offset))
    restored_value = _model_state(api, opener).get("settings", {}).get("mtp_enabled")
    restored_ok = (
        restored_value is True
        and restored_log["chat_completion_seen"]
        and restored_log["activated"]
        and bool(restored_log["summaries"])
        and verification.get("status") == 200
        and verification.get("finish") == "stop"
        and bool(str(verification.get("answer", "")).strip())
    )
    api.note(
        verification,
        {
            "mtp_log": restored_log,
            "restoration": {
                "setting_restored_true": restored_value is True,
                "http_status_200": verification.get("status") == 200,
                "response_finished": verification.get("finish") == "stop",
                "response_nonempty": bool(
                    str(verification.get("answer", "")).strip()
                ),
                "target_reload": restore_result or (transitions[-1] if transitions else None),
                "verified": restored_ok,
            },
        },
    )
    if not restored_ok:
        raise RuntimeError("MTP setting or runtime activation was not restored")
    if failure is not None:
        raise failure

    return {
        "baseline_rows": baseline,
        "disabled_rows": disabled,
        "verification_row": verification,
        "transitions": transitions,
        "transition_off": transitions[0] if transitions else None,
        "transition_restore": restore_result or (transitions[-1] if transitions else None),
        "restoration_verified": True,
    }
