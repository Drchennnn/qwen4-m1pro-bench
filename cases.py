#!/usr/bin/env python3
"""Portable benchmark cases for Qwen4/oMLX round two.

The runner supplies an ``api`` object.  This module never reads credentials and
never opens a network connection itself.  Generated fixtures contain only
synthetic data and are deterministic across runs.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import __future__
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


BUG_PROMPT = """下面这个 Python 函数应将已排序、可能重复的整数列表转为连续整数闭区间的 (start,end) 元组列表。用最小反例分别定位每个独立错误，再给修复后的 ranges(xs)，要求单趟、除输出外 O(1) 空间，保留输入。
def ranges(xs):
    a = b = xs[0]
    out = []
    for x in xs[1:]:
        if x != b + 1:
            out.append((a,b))
            a = x
        b = x
    return out"""

ASYNC_PROMPT = r'''下面的 Python 3.11 `SingleFlight` 希望把同一 key 的并发请求合并成一次 `_fetch`。要求：

1. 同一 key 同时只有一个 `_fetch`；不同 key 可并行。
2. 任一等待者被取消，不能取消共享 `_fetch`，也不能影响其他等待者。
3. `_fetch` 成功、抛异常或自身取消后都必须清理；下一次调用可重试。
4. 清理旧任务时必须确认映射中仍是该任务，不能误删后来创建的新任务。
5. 不得吞掉异常或取消；不能用轮询；保留现有构造器和 `_fetch` 注入方式。

修复以下代码。只输出完整可运行代码。

```python
import asyncio

class SingleFlight:
    def __init__(self, fetch):
        self._fetch = fetch
        self._inflight = {}

    async def get(self, key):
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key))
            self._inflight[key] = task
        try:
            return await task
        finally:
            self._inflight.pop(key, None)
```
'''


def _font(size: int, mono: bool = False) -> Any:
    from PIL import ImageFont

    candidates = [
        "/System/Library/Fonts/SFNSMono.ttf" if mono else "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/Monaco.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def _save_image(image: Any, path: Path) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG", optimize=False)
    return {"file": path.name, "width": image.width, "height": image.height, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def generate_visual_fixtures(out: Path) -> list[dict[str, Any]]:
    """Generate three privacy-free deterministic PNG fixtures."""
    from PIL import Image, ImageDraw

    fixture_dir = out / "fixtures"
    meta: list[dict[str, Any]] = []

    terminal = Image.new("RGB", (1440, 900), "#111827")
    draw = ImageDraw.Draw(terminal)
    draw.rounded_rectangle((35, 30, 1405, 870), 20, fill="#0b1020", outline="#334155", width=3)
    draw.rectangle((35, 30, 1405, 86), fill="#1e293b")
    for x, color in ((68, "#fb7185"), (104, "#fbbf24"), (140, "#4ade80")):
        draw.ellipse((x - 12, 46, x + 12, 70), fill=color)
    font = _font(27, mono=True)
    lines = [
        "$ python app.py",
        "Traceback (most recent call last):",
        '  File "app.py", line 14, in <module>',
        "    print(normalize([3, 6, 9]))",
        '  File "app.py", line 10, in normalize',
        "    return [x / total for x in values]",
        "ZeroDivisionError: division by zero",
        "",
        " 7 | def normalize(values):",
        " 8 |     total = sum(values) - 18",
        " 9 |     # return proportions whose sum is 1.0",
        "10 |     return [x / total for x in values]",
    ]
    y = 120
    for line in lines:
        fill = "#fb7185" if "ZeroDivisionError" in line else "#dbeafe"
        draw.text((75, y), line, font=font, fill=fill)
        y += 55
    meta.append({"id": "terminal", **_save_image(terminal, fixture_dir / "terminal_trace.png")})

    chart = Image.new("RGB", (1400, 900), "white")
    draw = ImageDraw.Draw(chart)
    title = _font(38)
    label = _font(27)
    value_font = _font(28, mono=True)
    draw.text((70, 35), "Synthetic build latency (ms)", font=title, fill="#111827")
    values = [("A", 120), ("B", 180), ("C", 150), ("D", 240), ("E", 210)]
    colors = ["#2563eb", "#7c3aed", "#0891b2", "#ea580c", "#16a34a"]
    base_y = 760
    for index, ((name, value), color) in enumerate(zip(values, colors)):
        x0 = 120 + index * 245
        height = value * 2.5
        draw.rounded_rectangle((x0, base_y - height, x0 + 140, base_y), 8, fill=color)
        draw.text((x0 + 30, base_y + 22), name, font=label, fill="#111827")
        draw.text((x0 + 31, base_y - height - 45), str(value), font=value_font, fill="#111827")
    draw.line((80, base_y, 1330, base_y), fill="#475569", width=3)
    meta.append({"id": "chart", "values": dict(values), **_save_image(chart, fixture_dir / "numeric_chart.png")})

    wire = Image.new("RGB", (1440, 1000), "#f8fafc")
    draw = ImageDraw.Draw(wire)
    heading = _font(30)
    body = _font(24)
    draw.rectangle((25, 25, 1415, 975), outline="#0f172a", width=4)
    draw.rectangle((25, 25, 1415, 130), fill="#dbeafe", outline="#0f172a", width=3)
    draw.text((65, 61), "NORTHSTAR", font=heading, fill="#0f172a")
    for x, item in ((980, "Docs"), (1100, "Pricing"), (1240, "Sign in")):
        draw.text((x, 63), item, font=body, fill="#0f172a")
    draw.rectangle((55, 175, 930, 535), fill="#e2e8f0", outline="#334155", width=3)
    draw.text((95, 220), "Ship reliable software", font=_font(44), fill="#0f172a")
    draw.text((95, 300), "Observe, diagnose, improve.", font=heading, fill="#334155")
    draw.rounded_rectangle((95, 385, 315, 455), 12, fill="#2563eb")
    draw.text((135, 405), "Start now", font=body, fill="white")
    draw.rectangle((970, 175, 1385, 535), fill="#bfdbfe", outline="#334155", width=3)
    draw.text((1080, 330), "HERO IMAGE", font=heading, fill="#1e3a8a")
    cards = [(55, "Fast setup"), (505, "Clear metrics"), (955, "Safe deploys")]
    for x, text in cards:
        draw.rounded_rectangle((x, 585, x + 390, 810), 14, fill="white", outline="#64748b", width=3)
        draw.ellipse((x + 28, 620, x + 88, 680), fill="#93c5fd")
        draw.text((x + 28, 710), text, font=heading, fill="#0f172a")
    draw.rectangle((25, 865, 1415, 975), fill="#0f172a")
    draw.text((65, 905), "© 2026 Northstar", font=body, fill="white")
    meta.append({"id": "wireframe", **_save_image(wire, fixture_dir / "web_wireframe.png")})

    (fixture_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return meta


def _data_url(path: Path) -> str:
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _json_from_answer(answer: str) -> dict[str, Any]:
    candidates = re.findall(r"```(?:json)?\s*\n(.*?)```", answer, flags=re.S | re.I)
    candidates.append(answer)
    for candidate in candidates:
        try:
            value = json.loads(candidate.strip())
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue
    return {}


def _vision_message(path: Path, prompt: str) -> list[dict[str, Any]]:
    return [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": _data_url(path)}},
        ],
    }]


def _grade_terminal(answer: str) -> dict[str, Any]:
    obj = _json_from_answer(answer)
    exc_text = str(obj.get("exception", "")).lower()
    func_text = str(obj.get("function", "")).lower()
    root_text = str(obj.get("root_cause", "")).lower()
    fix_text = str(obj.get("minimal_fix", "")).lower()
    root_compact = root_text.replace(" ", "")
    checks = {
        "exception": "zerodivisionerror" in exc_text,
        "fault_line": str(obj.get("fault_line", "")).strip() == "10",
        "function": "normalize" in func_text,
        "root_expression": "sum(values)-18" in root_compact,
        "zero_total": any(tok in root_text for tok in ("= 0", "=0", "为 0", "为0", "zero", "零")),
        "guard_or_formula_fix": bool(fix_text.strip()) and any(
            term in fix_text
            for term in ("if total", "total == 0", "sum(values)", "移除", "去掉", "删除", "- 18", "-18", "guard", "检查", "校验")
        ),
    }
    return {"passed": sum(checks.values()), "total": len(checks), "checks": checks, "parsed": obj}


def _grade_chart(answer: str) -> dict[str, Any]:
    obj = _json_from_answer(answer)
    expected = {"A": 120, "B": 180, "C": 150, "D": 240, "E": 210}
    extracted = obj.get("values", {}) if isinstance(obj.get("values"), dict) else {}
    checks = {f"value_{key}": extracted.get(key) == value for key, value in expected.items()}
    checks.update({
        "maximum": obj.get("maximum_label") == "D",
        "range": obj.get("range_ms") == 120,
        "mean": obj.get("mean_ms") == 180,
        "D_minus_B": obj.get("d_minus_b_ms") == 60,
    })
    return {"passed": sum(checks.values()), "total": len(checks), "checks": checks, "parsed": obj}


def _extract_html(answer: str) -> str:
    fenced = re.findall(r"```(?:html)?\s*\n(.*?)```", answer, flags=re.S | re.I)
    return (fenced[-1] if fenced else answer).strip()


def _grade_wireframe(answer: str) -> dict[str, Any]:
    html = _extract_html(answer)
    # Strip HTML and CSS comments so commented-out keywords cannot satisfy static checks.
    stripped = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
    low = stripped.lower()
    style_blocks = "\n".join(re.findall(r"<style(?:\s[^>]*)?>(.*?)</style>", low, flags=re.S))
    checks = {
        "document": "<html" in low and "</html>" in low,
        "single_file_css": bool(style_blocks.strip()) and not re.search(r"(?:src|href)\s*=\s*['\"]https?", low),
        "brand": "northstar" in low,
        "navigation": all(token in low for token in ("docs", "pricing", "sign in")),
        "hero_copy": "ship reliable software" in low and "observe, diagnose, improve" in low,
        "cta": "start now" in low,
        "hero_two_columns": ("grid-template-columns" in style_blocks or "display:flex" in style_blocks or "display: flex" in style_blocks) and "hero image" in low,
        "three_cards": all(token in low for token in ("fast setup", "clear metrics", "safe deploys")),
        "footer": "2026 northstar" in low,
        "responsive_rule": "@media" in style_blocks,
    }
    return {"passed": sum(checks.values()), "total": len(checks), "checks": checks, "html_chars": len(html)}


def vision(api: Any) -> list[dict[str, Any]]:
    """Generate fixtures, call the OpenAI-compatible vision endpoint, and score."""
    meta = generate_visual_fixtures(api.out)
    fixture_dir = api.out / "fixtures"
    specs = [
        (
            "vision_terminal",
            fixture_dir / "terminal_trace.png",
            "读取截图并只返回 JSON。字段必须为 exception、fault_line（整数）、function、root_cause、minimal_fix。精确识别异常、出错行和代码根因。",
            _grade_terminal,
        ),
        (
            "vision_chart",
            fixture_dir / "numeric_chart.png",
            "读取柱状图并只返回 JSON。格式：{\"values\":{\"A\":整数,...,\"E\":整数},\"maximum_label\":字符串,\"range_ms\":整数,\"mean_ms\":整数,\"d_minus_b_ms\":整数}。不得估算。",
            _grade_chart,
        ),
        (
            "vision_wireframe",
            fixture_dir / "web_wireframe.png",
            "把线框图还原为完整、可独立保存的单文件 HTML/CSS。精确保留所有可见文本、导航、左右两栏 hero、三个横排卡片和深色页脚；增加窄屏响应式规则。只输出 HTML 代码。",
            _grade_wireframe,
        ),
    ]
    rows = []
    for label, path, prompt, grader in specs:
        row = api.chat(label, _vision_message(path, prompt), effort="off", max_tokens=1800, temperature=0)
        image_meta = next(item for item in meta if item["file"] == path.name)
        api.note(row, {"fixture": image_meta, "evaluation": grader(row.get("answer", ""))})
        rows.append(row)
    return rows


_COMMON_NODES = {
    ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.arguments, ast.arg,
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Return, ast.If, ast.For,
    ast.Try, ast.ExceptHandler, ast.Raise, ast.Pass, ast.Break, ast.Continue, ast.Delete,
    ast.With, ast.AsyncWith,
    ast.Await, ast.Call, ast.Name, ast.Load, ast.Store, ast.Del, ast.Attribute, ast.Subscript,
    ast.Slice, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.ListComp,
    ast.comprehension, ast.BinOp, ast.BoolOp, ast.Compare, ast.UnaryOp, ast.Add, ast.Sub,
    ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.And, ast.Or, ast.Not, ast.Eq, ast.NotEq,
    ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot, ast.In, ast.NotIn, ast.keyword,
    ast.JoinedStr, ast.FormattedValue, ast.IfExp, ast.Lambda, ast.alias,
}


def _extract_python(answer: str, required: str) -> str:
    fenced = re.findall(r"```(?:python|py)?\s*\n(.*?)```", answer, flags=re.S | re.I)
    # Answers may quote the broken input before presenting a repair.  The last
    # matching code block is therefore the delivered implementation.
    for source in list(reversed(fenced)) + [answer]:
        if re.search(rf"(?m)^(?:async\s+)?(?:def|class)\s+{re.escape(required)}\b", source):
            return source.strip()
    return ""


def _validate_tree(tree: ast.AST, allowed_attributes: set[str], allow_asyncio_import: bool) -> None:
    local_methods = {method.name for cls in tree.body if isinstance(cls, ast.ClassDef)
                     for method in cls.body if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and not method.name.startswith("__")}
    for node in ast.walk(tree):
        if type(node) not in _COMMON_NODES | ({ast.Import} if allow_asyncio_import else set()):
            raise ValueError(f"disallowed AST node: {type(node).__name__}")
        if isinstance(node, ast.Import):
            if any(alias.name != "asyncio" for alias in node.names):
                raise ValueError("only asyncio import is allowed")
        if isinstance(node, ast.Attribute) and node.attr not in allowed_attributes:
            if not (isinstance(node.value, ast.Name) and node.value.id == "self"
                    and node.attr in local_methods):
                raise ValueError(f"disallowed attribute: {node.attr}")
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and abs(node.value) > 100_000:
            raise ValueError(f"disallowed numeric literal magnitude: {node.value}")
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ValueError(f"disallowed name: {node.id}")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.decorator_list:
                raise ValueError("decorators are not allowed")
            if node.name.startswith("__") and node.name != "__init__":
                raise ValueError(f"disallowed method: {node.name}")
        if isinstance(node, ast.ClassDef) and node.decorator_list:
            raise ValueError("class decorators are not allowed")


def _has_input_slice(fn_node: ast.FunctionDef) -> bool:
    param_names = {arg.arg for arg in fn_node.args.args}
    for node in ast.walk(fn_node):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Slice)
            and isinstance(node.value, ast.Name)
            and node.value.id in param_names
        ):
            return True
    return False


def _grade_ranges_local(source: str) -> dict[str, Any]:
    try:
        parsed = ast.parse(source)
        functions = [node for node in parsed.body if isinstance(node, ast.FunctionDef) and node.name == "ranges"]
        if not functions:
            raise ValueError("ranges function missing")
        fn_node = functions[-1]
        no_input_slice = not _has_input_slice(fn_node)
        tree = ast.fix_missing_locations(ast.Module(body=[fn_node], type_ignores=[]))
        _validate_tree(tree, {"append"}, False)
        safe = {"len": len, "range": range, "list": list, "tuple": tuple, "iter": iter, "next": next, "enumerate": enumerate, "StopIteration": StopIteration}
        namespace: dict[str, Any] = {"__builtins__": safe}
        code = compile(tree, "<ranges-answer>", "exec", flags=__future__.annotations.compiler_flag)
        exec(code, namespace, namespace)
        fn = namespace["ranges"]
        cases = [
            ([], []), ([5], [(5, 5)]), ([1, 1, 1], [(1, 1)]),
            ([1, 2, 3], [(1, 3)]), ([1, 2, 4, 7, 8], [(1, 2), (4, 4), (7, 8)]),
            ([-3, -3, -2, 0, 0, 1, 4], [(-3, -2), (0, 1), (4, 4)]),
        ]
        checks = {}
        input_preserved = True
        for index, (values, expected) in enumerate(cases):
            original = list(values)
            result = fn(values)
            checks[f"case_{index}"] = result == expected
            input_preserved = input_preserved and values == original
        probe = fn([1, 2])
        checks["list_result"] = type(probe) is list
        checks["input_preserved"] = input_preserved
        return {
            "passed": sum(checks.values()),
            "total": len(checks),
            "checks": checks,
            "space_o1_no_input_slice": no_input_slice,
        }
    except BaseException as exc:
        return {"passed": 0, "total": 8, "error": f"{type(exc).__name__}: {exc}"}


def _grade_ranges_worker(source: str, queue: Any) -> None:
    queue.put(_grade_ranges_local(source))


async def _singleflight_dynamic(cls: type) -> dict[str, Any]:
    checks: dict[str, bool] = {}

    async def cancellation() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        calls = 0
        async def fetch(key: str) -> str:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return key
        flight = cls(fetch)
        one = asyncio.create_task(flight.get("x"))
        await started.wait()
        two = asyncio.create_task(flight.get("x"))
        await asyncio.sleep(0)
        one.cancel()
        await asyncio.gather(one, return_exceptions=True)
        if two.done():
            raise AssertionError("shared task was cancelled")
        release.set()
        if await two != "x" or calls != 1:
            raise AssertionError("deduplication failed")

    async def retry() -> None:
        calls = 0
        async def fetch(key: str) -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("first")
            return key
        flight = cls(fetch)
        try:
            await flight.get("r")
        except ValueError:
            pass
        await asyncio.sleep(0)
        if await flight.get("r") != "r" or calls != 2:
            raise AssertionError("retry failed")

    async def parallel() -> None:
        started = {key: asyncio.Event() for key in "ab"}
        release = asyncio.Event()
        async def fetch(key: str) -> str:
            started[key].set()
            await release.wait()
            return key
        flight = cls(fetch)
        tasks = [asyncio.create_task(flight.get(key)) for key in "ab"]
        await asyncio.gather(*(event.wait() for event in started.values()))
        release.set()
        if await asyncio.gather(*tasks) != ["a", "b"]:
            raise AssertionError("parallel keys failed")

    async def identity_guard() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        async def fetch(key: str) -> str:
            started.set()
            await release.wait()
            return key
        flight = cls(fetch)
        waiter = asyncio.create_task(flight.get("replace"))
        await started.wait()
        replacement = asyncio.create_task(asyncio.sleep(10))
        flight._inflight["replace"] = replacement
        release.set()
        try:
            if await waiter != "replace":
                raise AssertionError("wrong result")
            await asyncio.sleep(0)
            if flight._inflight.get("replace") is not replacement:
                raise AssertionError("old completion removed replacement")
        finally:
            replacement.cancel()
            await asyncio.gather(replacement, return_exceptions=True)

    for name, scenario in (
        ("cancellation_and_dedup", cancellation),
        ("retry", retry),
        ("parallel_keys", parallel),
        ("identity_guard", identity_guard),
    ):
        try:
            await asyncio.wait_for(scenario(), 1.0)
            checks[name] = True
        except BaseException:
            checks[name] = False
    return {"passed": sum(checks.values()), "total": len(checks), "checks": checks}


def _grade_async_local(source: str) -> dict[str, Any]:
    try:
        parsed = ast.parse(source)
        attrs = {
            "_fetch", "_inflight", "_cleanup", "_lock", "create_task", "shield",
            "add_done_callback", "get", "pop", "cancel", "cancelled", "done",
            "exception", "set_result", "setdefault", "Lock", "Task", "Future",
            "Callable", "Awaitable", "Any",
        }
        body = [node for node in parsed.body if isinstance(node, ast.ClassDef) and node.name == "SingleFlight"]
        if not any(node.name == "SingleFlight" for node in body):
            raise ValueError("SingleFlight class missing")
        tree = ast.fix_missing_locations(ast.Module(body=[body[-1]], type_ignores=[]))
        _validate_tree(tree, attrs, True)
        safe = {"object": object, "__build_class__": __build_class__}
        namespace: dict[str, Any] = {"__builtins__": safe, "__name__": "model_answer", "asyncio": asyncio}
        code = compile(tree, "<async-answer>", "exec", flags=__future__.annotations.compiler_flag)
        exec(code, namespace, namespace)
        return asyncio.run(_singleflight_dynamic(namespace["SingleFlight"]))
    except BaseException as exc:
        return {"passed": 0, "total": 4, "error": f"{type(exc).__name__}: {exc}"}


def _grade_async_worker(source: str, queue: Any) -> None:
    queue.put(_grade_async_local(source))


def _grade_in_subprocess(worker: Any, source: str, timeout: float = 4.0) -> dict[str, Any]:
    """Execute model code in a fresh isolated Python subprocess (no inherited memory/env)."""
    if not source:
        return {"passed": 0, "total": 0, "error": "required code was not delivered"}
    kind = "ranges" if worker is _grade_ranges_worker else "async"
    # Works from both loose .py files and a zipapp .pyz archive without inheriting
    # parent credentials or calling fork() after background threads exist.
    mod_file = Path(__file__).resolve()
    import_root = str(mod_file.parent)
    bootstrap = (
        "import json, resource, sys; "
        "resource.setrlimit(resource.RLIMIT_CPU, (3, 3)); "
        f"sys.path.insert(0, {import_root!r}); "
        "import cases; "
        "src = sys.stdin.read(); "
        "fn = cases._grade_ranges_local if sys.argv[1] == 'ranges' else cases._grade_async_local; "
        "print(json.dumps(fn(src), ensure_ascii=False))"
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-I", "-c", bootstrap, kind],
            input=source,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"passed": 0, "total": 0, "error": f"grader timeout after {timeout}s"}
    if completed.returncode != 0 or not completed.stdout.strip():
        return {"passed": 0, "total": 0, "error": f"grader exited {completed.returncode}"}
    try:
        return json.loads(completed.stdout.strip().splitlines()[-1])
    except json.JSONDecodeError:
        return {"passed": 0, "total": 0, "error": "grader returned non-JSON output"}


def sampling(api: Any) -> list[dict[str, Any]]:
    """Repeat both round-one failures with Qwen's recommended thinking sampler."""
    rows = []
    for task, prompt, required, worker in (
        ("ranges", BUG_PROMPT, "ranges", _grade_ranges_worker),
        ("singleflight", ASYNC_PROMPT, "SingleFlight", _grade_async_worker),
    ):
        for effort in ("low", "high"):
            row = api.chat(
                f"sampling_{task}_{effort}",
                [{"role": "user", "content": prompt}],
                effort=effort,
                max_tokens=4096,
                temperature=1.0,
                top_p=0.95,
                top_k=20,
                min_p=0,
                presence_penalty=0,
                repetition_penalty=1,
            )
            source = _extract_python(row.get("answer", ""), required)
            evaluation = _grade_in_subprocess(worker, source)
            evaluation["delivered_code"] = bool(source)
            evaluation["official_sampler"] = {
                "temperature": 1.0,
                "top_p": 0.95,
                "top_k": 20,
                "min_p": 0,
                "presence_penalty": 0,
                "repetition_penalty": 1,
            }
            api.note(row, {"evaluation": evaluation})
            rows.append(row)
    return rows


def _anthropic_text(events: list[dict[str, Any]]) -> str:
    parts = []
    for event in events:
        data = event.get("data", event)
        delta = data.get("delta", {}) if isinstance(data, dict) else {}
        if isinstance(delta, dict) and isinstance(delta.get("text"), str):
            parts.append(delta["text"])
        if isinstance(data, dict) and isinstance(data.get("content"), list):
            parts.extend(block.get("text", "") for block in data["content"] if block.get("type") == "text")
    return "".join(parts)


def _anthropic_tool(events: list[dict[str, Any]]) -> dict[str, Any]:
    tool: dict[str, Any] = {}
    fragments: list[str] = []
    for event in events:
        data = event.get("data", event)
        if not isinstance(data, dict):
            continue
        block = data.get("content_block", {})
        if isinstance(block, dict) and block.get("type") == "tool_use":
            tool.update({key: block.get(key) for key in ("id", "name", "input")})
        delta = data.get("delta", {})
        if isinstance(delta, dict) and isinstance(delta.get("partial_json"), str):
            fragments.append(delta["partial_json"])
    if fragments:
        try:
            tool["input"] = json.loads("".join(fragments))
        except json.JSONDecodeError:
            tool["input_raw"] = "".join(fragments)
    return tool


def _event_types(events: list[dict[str, Any]]) -> list[str]:
    result = []
    for event in events:
        kind = event.get("event") or event.get("type")
        data = event.get("data")
        if not kind and isinstance(data, dict):
            kind = data.get("type")
        if kind:
            result.append(str(kind))
    return result


def anthropic(api: Any) -> list[dict[str, Any]]:
    """Exercise Anthropic streaming, tool_use, and tool_result continuation."""
    common = {
        "model": api.model,
        "max_tokens": 256,
        "stream": True,
        "temperature": 0,
        "thinking": {"type": "disabled"},
    }
    normal = api.messages("anthropic_stream", {
        **common,
        "messages": [{"role": "user", "content": "只回复字符串 ANTHROPIC_STREAM_OK，不要加其他内容。"}],
    })
    normal_events = normal.get("events", [])
    normal_text = _anthropic_text(normal_events).strip()
    api.note(normal, {"evaluation": {
        "text_exact": normal_text == "ANTHROPIC_STREAM_OK",
        "event_types": _event_types(normal_events),
        "has_message_start": "message_start" in _event_types(normal_events),
        "has_message_stop": "message_stop" in _event_types(normal_events),
    }})

    tools = [{
        "name": "lookup_build",
        "description": "Look up a synthetic build by branch name.",
        "input_schema": {
            "type": "object",
            "properties": {"branch": {"type": "string"}},
            "required": ["branch"],
            "additionalProperties": False,
        },
    }]
    first = api.messages("anthropic_tool_use", {
        **common,
        "tools": tools,
        "tool_choice": {"type": "tool", "name": "lookup_build"},
        "messages": [{"role": "user", "content": "用工具查询 release-orchid 分支，然后汇报构建状态。"}],
    })
    first_events = first.get("events", [])
    call = _anthropic_tool(first_events)
    api.note(first, {"evaluation": {
        "tool": call,
        "event_types": _event_types(first_events),
        "valid_tool_use": call.get("name") == "lookup_build" and call.get("input") == {"branch": "release-orchid"} and bool(call.get("id")),
    }})

    call_id = call.get("id")
    if not call_id:
        # A tool_result cannot be linked without a real server-issued ID.
        # Stop this chain instead of fabricating an invalid transcript.
        return [normal, first]
    call_input = call.get("input") if isinstance(call.get("input"), dict) else {"branch": "release-orchid"}
    final = api.messages("anthropic_tool_result", {
        **common,
        "tools": tools,
        "messages": [
            {"role": "user", "content": "用工具查询 release-orchid 分支，然后汇报构建状态。"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": call_id, "name": "lookup_build", "input": call_input}]},
            {"role": "user", "content": [{
                "type": "tool_result",
                "tool_use_id": call_id,
                "content": json.dumps({"build_id": "ORC-204", "status": "passed", "passed": 64, "total": 64}),
            }]},
        ],
    })
    final_events = final.get("events", [])
    final_text = _anthropic_text(final_events)
    checks = {
        "build_id": "ORC-204" in final_text,
        "status": "passed" in final_text.lower() or "通过" in final_text,
        "passed_count": "64" in final_text,
        "message_stop": "message_stop" in _event_types(final_events),
    }
    api.note(final, {"evaluation": {"passed": sum(checks.values()), "total": len(checks), "checks": checks, "text": final_text}})
    return [normal, first, final]


__all__ = [
    "ASYNC_PROMPT", "BUG_PROMPT", "anthropic", "generate_visual_fixtures", "sampling", "vision",
]
