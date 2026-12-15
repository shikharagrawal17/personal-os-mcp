#!/usr/bin/env python3
"""
ShikharOS Continuity Agent for macOS.

Zero-dependency (Python 3 stdlib only) daemon & CLI bridging macOS with ShikharOS:
- Universal Clipboard two-way sync (pbcopy / pbpaste + SHA-256 loop prevention)
- Handoff receiver (native macOS notifications + click/command to open URLs or notes)
- Send active Chrome/Safari/Arc browser tab or Mac clipboard via Handoff
- Live SSE stream (/v1/device/continuity/stream) + periodic heartbeat (battery, charging, active app)
- Find My / Ping listener (plays Ping sound + macOS notification)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

CONFIG_DIR = Path.home() / ".config" / "shikharos"
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULT_URL = "https://personal-os-mcp-u6lw.onrender.com"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_repo_env() -> Dict[str, str]:
    env_path = Path(__file__).resolve().parent.parent / ".env"
    vals: Dict[str, str] = {}
    if not env_path.exists():
        return vals
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def load_config() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    repo_env = _read_repo_env()
    host_clean = socket.gethostname().split(".")[0] or "Mac"
    device_id = cfg.get("device_id") or f"mac-{re.sub(r'[^a-zA-Z0-9_-]+', '-', host_clean).lower()}"
    url = os.environ.get("SHIKHAROS_URL") or cfg.get("url") or repo_env.get("PUBLIC_BASE_URL") or DEFAULT_URL
    if not url.startswith("http"):
        url = DEFAULT_URL
    token = os.environ.get("DEVICE_BEARER_TOKEN") or cfg.get("token") or repo_env.get("DEVICE_BEARER_TOKEN") or ""
    return {
        "url": url.rstrip("/"),
        "token": token.strip(),
        "device_id": device_id[:120],
        "device_name": cfg.get("device_name") or host_clean,
        "auto_open_handoff": bool(cfg.get("auto_open_handoff", False)),
    }


def save_config(url: str, token: str, device_name: str = "", auto_open_handoff: bool = False) -> Dict[str, Any]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    current = load_config()
    cfg = {
        "url": url.strip().rstrip("/"),
        "token": token.strip(),
        "device_id": current["device_id"],
        "device_name": (device_name or current["device_name"]).strip(),
        "auto_open_handoff": bool(auto_open_handoff),
    }
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.chmod(CONFIG_FILE, 0o600)
    return cfg


def api_request(cfg: Dict[str, Any], path: str, method: str = "GET", payload: Optional[Dict[str, Any]] = None) -> Any:
    if not cfg["token"]:
        raise RuntimeError("Missing DEVICE_BEARER_TOKEN. Run `python3 mac/continuity_agent.py configure` first.")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{cfg['url']}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {cfg['token']}",
            "Content-Type": "application/json",
            "User-Agent": "ShikharOS-Mac/0.3",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def mac_pbpaste() -> str:
    try:
        res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=2)
        return res.stdout if res.returncode == 0 else ""
    except Exception:
        return ""


def mac_pbcopy(text: str) -> None:
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=2)
    except Exception:
        pass


def mac_notify(title: str, message: str, sound: bool = True) -> None:
    t = title.replace('"', "'")[:100]
    m = message.replace('"', "'").replace("\n", " ")[:180]
    sound_part = ' sound name "Glass"' if sound else ""
    script = f'display notification "{m}" with title "{t}"{sound_part}'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=3)
    except Exception:
        pass


def mac_battery() -> Tuple[Optional[int], Optional[bool]]:
    try:
        out = subprocess.check_output(["pmset", "-g", "batt"], text=True, timeout=2)
        m = re.search(r"(\d{1,3})%;\s*([^;]+);", out)
        if not m:
            return None, None
        pct = int(m.group(1))
        state = m.group(2).strip().lower()
        return pct, ("charging" in state or "ac attached" in state or "charged" in state)
    except Exception:
        return None, None


def mac_frontmost_app() -> str:
    try:
        out = subprocess.check_output(
            ["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
            text=True,
            timeout=2,
        )
        return out.strip()[:120]
    except Exception:
        return ""


def mac_active_browser_tab() -> Tuple[str, str]:
    """Return (title, url) from frontmost Safari, Google Chrome, or Arc tab if open."""
    scripts = [
        (
            "Google Chrome",
            'tell application "Google Chrome" to return (title of active tab of front window) & "\n" & (URL of active tab of front window)',
        ),
        (
            "Safari",
            'tell application "Safari" to return (name of current tab of front window) & "\n" & (URL of current tab of front window)',
        ),
        (
            "Arc",
            'tell application "Arc" to return (title of active tab of front window) & "\n" & (URL of active tab of front window)',
        ),
    ]
    front = mac_frontmost_app()
    ordered = sorted(scripts, key=lambda pair: 0 if pair[0].lower() in front.lower() else 1)
    for app_name, sc in ordered:
        try:
            running = subprocess.check_output(
                ["osascript", "-e", f'application "{app_name}" is running'], text=True, timeout=2
            ).strip()
            if running != "true":
                continue
            out = subprocess.check_output(["osascript", "-e", sc], text=True, timeout=2).strip()
            if "\n" in out:
                title, url = out.split("\n", 1)
                if url.startswith("http"):
                    return title.strip(), url.strip()
        except Exception:
            continue
    return "", ""


class ContinuityDaemon:
    def __init__(self, cfg: Dict[str, Any], sync_clipboard: bool = True) -> None:
        self.cfg = cfg
        self.sync_clipboard = sync_clipboard
        self.stop_event = threading.Event()
        self.last_clip_hash = _sha256(mac_pbpaste()) if mac_pbpaste().strip() else ""
        self.lock = threading.Lock()

    def send_heartbeat(self) -> None:
        batt, charging = mac_battery()
        active_app = mac_frontmost_app()
        try:
            api_request(
                self.cfg,
                "/v1/device/continuity/heartbeat",
                method="POST",
                payload={
                    "device_id": self.cfg["device_id"],
                    "name": self.cfg["device_name"],
                    "platform": "mac",
                    "battery_level": batt,
                    "is_charging": charging,
                    "active_app": active_app,
                    "capabilities": "clipboard,handoff,drops,notifications,sse,menubar",
                },
            )
        except Exception as exc:
            print(f"[heartbeat] {exc}", file=sys.stderr)

    def apply_remote_clipboard(self, item: Optional[Dict[str, Any]]) -> None:
        if not item or not self.sync_clipboard:
            return
        content = (item.get("content") or "").strip()
        if not content:
            return
        src_id = item.get("source_device_id") or ""
        if src_id == self.cfg["device_id"]:
            return
        chash = _sha256(content)
        with self.lock:
            if chash == self.last_clip_hash:
                return
            self.last_clip_hash = chash
            mac_pbcopy(content)
        src = item.get("source_device_name") or item.get("source_platform") or "Device"
        print(f"[clipboard <- {src}] {content[:80]}")

    def handle_incoming_drop(self, item: Dict[str, Any]) -> None:
        if item.get("source_device_id") == self.cfg["device_id"]:
            return
        fn = item.get("filename") or "File"
        src = item.get("source_device_name") or "Device"
        mac_notify(f"📦 AirDrop from {src}", fn, sound=True)

    def handle_mirrored_notification(self, item: Dict[str, Any]) -> None:
        app_lbl = item.get("app_label") or "Phone"
        title = item.get("title") or "Notification"
        body = item.get("body") or ""
        mac_notify(f"📱 {app_lbl} · {title}", body, sound=True)

    def handle_incoming_handoff(self, item: Dict[str, Any]) -> None:
        target = (item.get("target_device_id") or "").strip()
        if target and target != self.cfg["device_id"]:
            return
        if item.get("source_device_id") == self.cfg["device_id"]:
            return
        title = item.get("title") or "Handoff"
        url = item.get("url") or ""
        src = item.get("source_device_name") or "Device"
        mac_notify(f"Handoff from {src}", title, sound=True)
        print(f"[handoff <- {src}] {title} {url}")
        if self.cfg.get("auto_open_handoff") and url.startswith("http"):
            subprocess.Popen(["open", url])
            try:
                api_request(
                    self.cfg,
                    f"/v1/device/continuity/handoffs/{item['id']}",
                    method="PATCH",
                    payload={"status": "opened"},
                )
            except Exception:
                pass

    def handle_ping(self, payload: Dict[str, Any]) -> None:
        target = (payload.get("target_device_id") or "").strip()
        if target and target != self.cfg["device_id"]:
            return
        msg = payload.get("message") or "Ping from ShikharOS"
        src = payload.get("source_device_name") or "ShikharOS"
        mac_notify(f"🔔 Ping from {src}", msg, sound=True)
        sound_file = "/System/Library/Sounds/Ping.aiff"
        if Path(sound_file).exists():
            subprocess.Popen(["afplay", sound_file])

    def bootstrap_state(self) -> None:
        try:
            st = api_request(self.cfg, f"/v1/device/continuity/state?device_id={self.cfg['device_id']}")
            self.apply_remote_clipboard(st.get("latest_clipboard"))
        except Exception as exc:
            print(f"[bootstrap] {exc}", file=sys.stderr)

    def clipboard_watcher(self) -> None:
        while not self.stop_event.is_set():
            if self.sync_clipboard:
                cur = mac_pbpaste()
                stripped = cur.strip()
                if stripped and len(stripped) <= 20000:
                    chash = _sha256(stripped)
                    should_push = False
                    with self.lock:
                        if chash != self.last_clip_hash:
                            self.last_clip_hash = chash
                            should_push = True
                    if should_push:
                        try:
                            api_request(
                                self.cfg,
                                "/v1/device/continuity/clipboard",
                                method="POST",
                                payload={
                                    "content": stripped,
                                    "source_device_id": self.cfg["device_id"],
                                    "source_device_name": self.cfg["device_name"],
                                    "source_platform": "mac",
                                },
                            )
                            print(f"[clipboard -> cloud] {stripped[:80]}")
                        except Exception as exc:
                            print(f"[clipboard push] {exc}", file=sys.stderr)
            self.stop_event.wait(2.5)

    def heartbeat_loop(self) -> None:
        while not self.stop_event.is_set():
            self.send_heartbeat()
            self.stop_event.wait(120)

    def sse_loop(self) -> None:
        last_id = 0
        while not self.stop_event.is_set():
            req = urllib.request.Request(
                f"{self.cfg['url']}/v1/device/continuity/stream?since={last_id}",
                headers={"Authorization": f"Bearer {self.cfg['token']}", "Accept": "text/event-stream"},
            )
            try:
                with urllib.request.urlopen(req, timeout=65) as resp:
                    print("[sse] connected to ShikharOS live stream")
                    ev_type = ""
                    data_lines = []
                    for raw_line in resp:
                        if self.stop_event.is_set():
                            break
                        line = raw_line.decode("utf-8", errors="ignore").rstrip("\r\n")
                        if not line:
                            if data_lines:
                                try:
                                    evt = json.loads("\n".join(data_lines))
                                    last_id = max(last_id, int(evt.get("id") or 0))
                                    etype = evt.get("type") or ev_type
                                    payload = evt.get("payload") or {}
                                    if etype == "clipboard.updated":
                                        self.apply_remote_clipboard(payload)
                                    elif etype == "handoff.created":
                                        self.handle_incoming_handoff(payload)
                                    elif etype == "drop.created":
                                        self.handle_incoming_drop(payload)
                                    elif etype == "notification.mirrored":
                                        self.handle_mirrored_notification(payload)
                                    elif etype == "device.ping":
                                        self.handle_ping(payload)
                                except Exception:
                                    pass
                            ev_type = ""
                            data_lines = []
                        elif line.startswith("event:"):
                            ev_type = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].strip())
            except Exception as exc:
                if not self.stop_event.is_set():
                    print(f"[sse] reconnecting ({exc})", file=sys.stderr)
                    self.stop_event.wait(4)

    def run(self) -> None:
        self.bootstrap_state()
        threads = [
            threading.Thread(target=self.heartbeat_loop, daemon=True),
            threading.Thread(target=self.clipboard_watcher, daemon=True),
            threading.Thread(target=self.sse_loop, daemon=True),
        ]
        for t in threads:
            t.start()
        try:
            while not self.stop_event.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.stop_event.set()


def install_launchagent(cfg: Dict[str, Any]) -> Path:
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    plist_path = agents_dir / "com.shikharos.continuity.plist"
    script_path = str(Path(__file__).resolve())
    py_exe = sys.executable
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.shikharos.continuity</string>
  <key>ProgramArguments</key>
  <array>
    <string>{py_exe}</string>
    <string>{script_path}</string>
    <string>daemon</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>SHIKHAROS_URL</key>
    <string>{cfg['url']}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>/tmp/shikharos-continuity.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/shikharos-continuity.err.log</string>
</dict>
</plist>
"""
    plist_path.write_text(plist, encoding="utf-8")
    subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
    subprocess.run(["launchctl", "load", str(plist_path)], check=False)
    return plist_path


def main() -> None:
    parser = argparse.ArgumentParser(description="ShikharOS Mac Continuity CLI & Daemon")
    sub = parser.add_subparsers(dest="cmd", required=True)

    c_p = sub.add_parser("configure", help="Save server URL and DEVICE_BEARER_TOKEN")
    c_p.add_argument("--url", default="")
    c_p.add_argument("--token", default="")
    c_p.add_argument("--name", default="")
    c_p.add_argument("--auto-open-handoff", action="store_true")

    d_p = sub.add_parser("daemon", help="Run live Continuity clipboard + SSE sync daemon")
    d_p.add_argument("--no-clipboard", action="store_true")

    p_p = sub.add_parser("push-clip", help="Push stdin, --text, or current Mac clipboard")
    p_p.add_argument("--text", default="")

    h_p = sub.add_parser("handoff", help="Send a URL/note/current browser tab via Handoff")
    h_p.add_argument("--url", default="")
    h_p.add_argument("--title", default="")
    h_p.add_argument("--text", default="")
    h_p.add_argument("--tab", action="store_true", help="Grab active Safari/Chrome/Arc browser tab")
    h_p.add_argument("--target", default="")

    sub.add_parser("devices", help="List connected devices")
    ping_p = sub.add_parser("ping", help="Ping / ring a device")
    ping_p.add_argument("--device-id", default="")
    ping_p.add_argument("--message", default="Ping from Mac")

    sub.add_parser("install-launchagent", help="Install & start background LaunchAgent on login")

    args = parser.parse_args()
    cfg = load_config()

    if args.cmd == "configure":
        url = args.url or input(f"HTTPS Gateway URL [{cfg['url']}]: ").strip() or cfg["url"]
        tok = args.token or input("DEVICE_BEARER_TOKEN: ").strip() or cfg["token"]
        name = args.name or input(f"Mac device name [{cfg['device_name']}]: ").strip() or cfg["device_name"]
        saved = save_config(url, tok, name, args.auto_open_handoff)
        print(f"Saved config to {CONFIG_FILE} (device_id={saved['device_id']})")
        return

    if args.cmd == "daemon":
        ContinuityDaemon(cfg, sync_clipboard=not args.no_clipboard).run()
    elif args.cmd == "push-clip":
        txt = args.text or mac_pbpaste()
        res = api_request(
            cfg,
            "/v1/device/continuity/clipboard",
            method="POST",
            payload={
                "content": txt,
                "source_device_id": cfg["device_id"],
                "source_device_name": cfg["device_name"],
                "source_platform": "mac",
            },
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "handoff":
        title, url, text = args.title, args.url, args.text
        if args.tab:
            t_tab, u_tab = mac_active_browser_tab()
            url = url or u_tab
            title = title or t_tab
        if not (title or url or text):
            text = mac_pbpaste()
        res = api_request(
            cfg,
            "/v1/device/continuity/handoffs",
            method="POST",
            payload={
                "title": title,
                "url": url,
                "text": text,
                "source_device_id": cfg["device_id"],
                "source_device_name": cfg["device_name"],
                "target_device_id": args.target or None,
            },
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "devices":
        print(json.dumps(api_request(cfg, "/v1/device/continuity/devices"), indent=2))
    elif args.cmd == "ping":
        res = api_request(
            cfg,
            "/v1/device/continuity/ping",
            method="POST",
            payload={"target_device_id": args.device_id, "message": args.message, "source_device_name": cfg["device_name"]},
        )
        print(json.dumps(res, indent=2))
    elif args.cmd == "install-launchagent":
        plist = install_launchagent(cfg)
        print(f"Installed & loaded {plist}")


if __name__ == "__main__":
    main()
