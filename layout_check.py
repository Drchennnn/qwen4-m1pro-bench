#!/usr/bin/env python3
"""Offline Chromium layout validation for the synthetic Northstar wireframe.

The checker extracts the ``vision_wireframe`` answer from the benchmark JSON,
rejects active or externally loaded content, renders it in a fresh headless
Chromium profile, and records real DOM bounding boxes at desktop and narrow
viewports.  It never opens model-provided URLs and never enables model scripts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import urlsplit
from urllib.request import urlopen


LABEL = "vision_wireframe"
TEXTS = {
    "brand": "northstar",
    "docs": "docs",
    "pricing": "pricing",
    "signin": "sign in",
    "hero_title": "ship reliable software",
    "hero_subtitle": "observe, diagnose, improve.",
    "cta": "start now",
    "hero_image": "hero image",
    "card_fast": "fast setup",
    "card_metrics": "clear metrics",
    "card_safe": "safe deploys",
    "footer": "2026 northstar",
}


def extract_html(answer: str) -> str:
    matches = re.findall(
        r"(?ms)^```(?:html)?\s*\n(.*?)^```[ \t]*(?=\n|$)", answer
    )
    return (matches[-1] if matches else answer).strip()


def strip_html_comments(html: str) -> str:
    return re.sub(r"<!--.*?-->", "", html, flags=re.S)


def validate_passive_html(html: str) -> list[str]:
    """Return rejection reasons for executable or externally loaded markup."""

    cleaned = strip_html_comments(html)
    checks = {
        "active element": r"<\s*(?:script|iframe|object|embed|link|base|form|audio|video|source)\b",
        "active meta directive": r"<\s*meta\b[^>]*\bhttp-equiv\s*=",
        "inline event handler": r"(?:[\s/])on[a-z]+\s*=",
        "external or scripted URL": r"(?:https?://|//[^\s]|javascript:|file:|ftp:)",
        "CSS import": r"@import\b",
        "CSS or image URL": r"\burl\s*\(",
        "source attribute": r"(?:[\s/])(?:src|srcset)\s*=",
        "SVG content": r"<\s*svg\b",
    }
    return [name for name, pattern in checks.items() if re.search(pattern, cleaned, re.I)]


def inject_policy(html: str) -> str:
    cleaned = strip_html_comments(html)
    policy = (
        "<meta charset=\"utf-8\"><meta name=\"viewport\" "
        "content=\"width=device-width,initial-scale=1\">"
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
        "style-src 'unsafe-inline'; img-src 'none'; font-src 'none'; "
        "connect-src 'none'; media-src 'none'; frame-src 'none';\">"
    )
    match = re.search(r"<head(?:\s[^>]*)?>", cleaned, re.I)
    if match:
        return cleaned[: match.end()] + policy + cleaned[match.end() :]
    return "<!doctype html><html><head>" + policy + "</head><body>" + cleaned + "</body></html>"


def find_chromium(explicit: str | None) -> str:
    candidates = [
        explicit,
        os.environ.get("CHROME_BIN"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    raise FileNotFoundError("Chromium/Chrome not found; pass --chrome /path/to/browser")


class CDP:
    """Minimal RFC 6455 client sufficient for the local DevTools protocol."""

    def __init__(self, websocket_url: str) -> None:
        parsed = urlsplit(websocket_url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port), timeout=10)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        request = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            f"Origin: http://{parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            response += self.sock.recv(4096)
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            status = response.split(b"\r\n", 1)[0].decode(errors="replace")
            raise RuntimeError(f"DevTools WebSocket handshake failed: {status}")
        self.next_id = 1

    def _recv_exact(self, size: int) -> bytes:
        output = b""
        while len(output) < size:
            chunk = self.sock.recv(size - len(output))
            if not chunk:
                raise ConnectionError("DevTools WebSocket closed")
            output += chunk
        return output

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65_536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = secrets.token_bytes(4)
        header.extend(mask)
        encoded = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.sendall(header + encoded)

    def _send_text(self, value: str) -> None:
        self._send_frame(0x1, value.encode())

    def _recv_text(self) -> str:
        first, second = self._recv_exact(2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if second & 0x80 else None
        payload = self._recv_exact(length)
        if mask:
            payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        if opcode == 0x9:
            self._send_frame(0xA, payload)
            return self._recv_text()
        if opcode == 0x8:
            raise ConnectionError("DevTools closed the WebSocket")
        return payload.decode()

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self._send_text(json.dumps({"id": request_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self._recv_text())
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise RuntimeError(f"CDP {method}: {message['error']}")
            return message.get("result", {})

    def close(self) -> None:
        self.sock.close()


def _wait_debug_port(profile: Path, process: subprocess.Popen[bytes]) -> tuple[int, str]:
    active = profile / "DevToolsActivePort"
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Chromium exited early with code {process.returncode}")
        if active.is_file():
            lines = active.read_text().splitlines()
            if len(lines) >= 2:
                return int(lines[0]), lines[1]
        time.sleep(0.05)
    raise TimeoutError("Chromium DevTools port did not become ready")


_METRICS_JS = r"""(() => {
  const wanted = WANTED_TEXT;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const nodes = Array.from(document.querySelectorAll('body *'));
  const result = {};
  for (const [key, text] of Object.entries(wanted)) {
    const exact = nodes.filter(el => norm(el.textContent) === text);
    const pool = exact.length ? exact : nodes.filter(el => norm(el.textContent).includes(text));
    pool.sort((a, b) => {
      const ar = a.getBoundingClientRect(), br = b.getBoundingClientRect();
      return ar.width * ar.height - br.width * br.height;
    });
    const el = pool[0];
    if (!el) { result[key] = null; continue; }
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    result[key] = {
      tag: el.tagName.toLowerCase(), text: norm(el.textContent),
      x: +r.x.toFixed(2), y: +r.y.toFixed(2), width: +r.width.toFixed(2),
      height: +r.height.toFixed(2), right: +r.right.toFixed(2), bottom: +r.bottom.toFixed(2),
      display: cs.display, visibility: cs.visibility, opacity: +cs.opacity,
      font_px: parseFloat(cs.fontSize) || null,
      visible: r.width > 0 && r.height > 0 && cs.display !== 'none' &&
        cs.visibility !== 'hidden' && +cs.opacity > 0
    };
  }
  return {viewport:{width:innerWidth,height:innerHeight}, document:{width:document.documentElement.scrollWidth,
    height:document.documentElement.scrollHeight}, elements:result};
})()"""


def _layout_checks(layout: dict[str, Any], narrow: bool) -> dict[str, bool]:
    e = layout["elements"]
    visible = lambda key: bool(e.get(key) and e[key]["visible"])
    required = ["brand", "hero_title", "hero_subtitle", "cta", "hero_image",
                "card_fast", "card_metrics", "card_safe", "footer"]
    checks = {f"visible_{key}": visible(key) for key in required}
    if narrow:
        cards = [e.get(key) for key in ("card_fast", "card_metrics", "card_safe")]
        checks.update({
            "hero_stacks": visible("cta") and visible("hero_image") and e["hero_image"]["y"] > e["cta"]["y"],
            "cards_stack": all(cards) and cards[0]["y"] < cards[1]["y"] < cards[2]["y"],
            "cards_fit_width": all(card and card["right"] <= layout["viewport"]["width"] + 1 for card in cards),
            "no_horizontal_overflow": layout["document"]["width"] <= layout["viewport"]["width"] + 1,
            "footer_below_cards": visible("footer") and bool(cards[2]) and e["footer"]["y"] > cards[2]["y"],
        })
    else:
        nav = [e.get(key) for key in ("docs", "pricing", "signin")]
        cards = [e.get(key) for key in ("card_fast", "card_metrics", "card_safe")]
        checks.update({
            "brand_in_header": visible("brand") and e["brand"]["y"] < 160,
            "navigation_row": all(nav) and max(x["y"] for x in nav) - min(x["y"] for x in nav) < 35,
            "hero_two_columns": visible("hero_title") and visible("hero_image") and e["hero_image"]["x"] > e["hero_title"]["x"] + 250,
            "cards_row": all(cards) and max(x["y"] for x in cards) - min(x["y"] for x in cards) < 80
                and cards[0]["x"] < cards[1]["x"] < cards[2]["x"],
            "no_horizontal_overflow": layout["document"]["width"] <= layout["viewport"]["width"] + 1,
            "footer_below_cards": visible("footer") and bool(cards[2]) and e["footer"]["y"] > cards[2]["y"],
        })
    return checks


def render_and_measure(
    html: str,
    *,
    chrome: str,
    screenshot: Path | None = None,
) -> dict[str, Any]:
    safe_html = inject_policy(html)
    with tempfile.TemporaryDirectory(prefix="qwen4-layout-") as temporary:
        profile = Path(temporary) / "profile"
        command = [
            chrome, "--headless=new", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "--no-first-run", "--disable-sync",
            "--disable-extensions", "--disable-background-networking",
            "--disable-component-update", "--disable-default-apps",
            "--host-resolver-rules=MAP * 0.0.0.0, EXCLUDE localhost",
            "about:blank",
        ]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        client: CDP | None = None
        try:
            port, browser_path = _wait_debug_port(profile, process)
            pages = json.loads(urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5).read())
            page = next(item for item in pages if item.get("type") == "page")
            client = CDP(page["webSocketDebuggerUrl"])
            version = CDP(f"ws://127.0.0.1:{port}{browser_path}")
            try:
                browser_version = version.call("Browser.getVersion")
            finally:
                version.close()
            client.call("Page.enable")
            client.call("Emulation.setScriptExecutionDisabled", {"value": True})
            client.call("Network.enable")
            client.call("Network.setBlockedURLs", {"urls": ["http://*", "https://*", "file://*", "ftp://*"]})
            frame = client.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
            results: dict[str, Any] = {}
            for name, width, height in (("desktop", 1440, 1000), ("narrow", 390, 844)):
                client.call("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
                })
                client.call("Page.setDocumentContent", {"frameId": frame, "html": safe_html})
                expression = _METRICS_JS.replace("WANTED_TEXT", json.dumps(TEXTS))
                measured = client.call("Runtime.evaluate", {
                    "expression": expression, "returnByValue": True, "awaitPromise": True,
                })["result"]["value"]
                checks = _layout_checks(measured, narrow=name == "narrow")
                results[name] = {
                    **measured,
                    "checks": checks,
                    "passed": sum(checks.values()),
                    "total": len(checks),
                }
                if name == "desktop" and screenshot:
                    shot = client.call("Page.captureScreenshot", {
                        "format": "png", "fromSurface": True,
                        "clip": {"x": 0, "y": 0, "width": 1440,
                                 "height": min(1000, measured["document"]["height"]), "scale": 0.5},
                    })
                    content = base64.b64decode(shot["data"])
                    screenshot.parent.mkdir(parents=True, exist_ok=True)
                    screenshot.write_bytes(content)
                    results["screenshot"] = {
                        "file": screenshot.name,
                        "bytes": len(content),
                        "sha256": hashlib.sha256(content).hexdigest(),
                        "render_scale": 0.5,
                    }
            return {
                "browser": {
                    "product": browser_version.get("product"),
                    "protocol_version": browser_version.get("protocolVersion"),
                },
                "network_blocked": True,
                "model_scripts_executed": False,
                "viewports": results,
            }
        finally:
            if client:
                client.close()
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("requests_json", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--chrome")
    args = parser.parse_args()

    payload = json.loads(args.requests_json.read_text())
    rows = payload if isinstance(payload, list) else payload.get("requests", [])
    row = next((item for item in rows if item.get("label") == LABEL), None)
    evidence: dict[str, Any] = {
        "source": {"label": LABEL, "requests_file": args.requests_json.name},
        "status": "not_run",
    }
    if not row or not str(row.get("answer", "")).strip():
        evidence.update({"status": "no_response", "reason": "vision_wireframe answer unavailable"})
    else:
        html = extract_html(str(row["answer"]))
        rejections = validate_passive_html(html)
        evidence["source"].update({
            "answer_sha256": hashlib.sha256(str(row["answer"]).encode()).hexdigest(),
            "html_sha256": hashlib.sha256(html.encode()).hexdigest(),
            "html_chars": len(html),
        })
        if rejections:
            evidence.update({
                "status": "rejected_active_content",
                "rejection_reasons": rejections,
                "model_scripts_executed": False,
            })
        else:
            evidence.update({
                "status": "ok",
                **render_and_measure(
                    html, chrome=find_chromium(args.chrome), screenshot=args.screenshot
                ),
            })
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": evidence["status"], "output": args.output.name}))
    return 0 if evidence["status"] in {"ok", "no_response"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
