#!/usr/bin/env python3
"""HiBy R4 HTTP 桥控制脚本（给 Home Assistant 的 shell_command / command_line 用）。

用法：
  hiby_http_ctl.py status | play | pause | next | prev | volume_get | volume <0-100>

R4 本机运行桥接服务（Media Control Bridge，默认 :8765），HA 只发 HTTP 请求，
不依赖无线调试 / ADB。

配置来源（按优先级）：
  1. 环境变量 HIBY_BRIDGE / HIBY_SECRET
  2. 上一级目录 configuration.yaml 里的 hiby_am: 段（bridge / secret）
  3. 默认桥接地址 http://hiby-r4.local:8765；secret 留空则拒绝发请求
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

TIMEOUT = 3
DEFAULT_BRIDGE = "http://hiby-r4.local:8765"


def _load_cfg():
    base = os.environ.get("HIBY_BRIDGE", "").strip()
    secret = os.environ.get("HIBY_SECRET", "").strip()
    cfg = Path(__file__).resolve().parent.parent / "configuration.yaml"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    inblk = False
    for ln in lines:
        if re.match(r"^hiby_am:\s*$", ln):
            inblk = True
            continue
        if inblk:
            if ln and not ln[0].isspace():
                break
            m = re.match(r"^\s+(bridge|secret):\s*(\S+)\s*$", ln)
            if m:
                if m.group(1) == "bridge" and not base:
                    base = m.group(2).strip("'\"")
                elif m.group(1) == "secret" and not secret:
                    secret = m.group(2).strip("'\"")
    return base or DEFAULT_BRIDGE, secret


BASE, SECRET = _load_cfg()


def post(path):
    if not SECRET:
        print("ERR: 未配置桥接 secret（configuration.yaml 的 hiby_am.secret 或环境变量 HIBY_SECRET）", file=sys.stderr)
        return ""
    req = urllib.request.Request(BASE + path, data=b"", method="POST")
    req.add_header("X-Secret", SECRET)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read().decode("utf-8", "replace").strip()
    except Exception as exc:
        print("ERR: %s" % exc, file=sys.stderr)
        return ""


def get_json(path):
    if not SECRET:
        return {}
    req = urllib.request.Request(BASE + path)
    req.add_header("X-Secret", SECRET)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return {}


def main():
    if len(sys.argv) < 2:
        print("usage: hiby_http_ctl.py status|play|pause|next|prev|volume_get|volume N", file=sys.stderr)
        return 2

    cmd = sys.argv[1]
    simple = {
        "play": "/play",
        "pause": "/pause",
        "next": "/next",
        "prev": "/prev",
    }
    if cmd in simple:
        print(post(simple[cmd]))
        return 0 if SECRET else 2

    if cmd == "volume" and len(sys.argv) >= 3:
        try:
            level = max(0, min(100, int(float(sys.argv[2]))))
        except ValueError:
            print("ERR: bad volume", file=sys.stderr)
            return 2
        print(post("/volume?index=%d" % level))
        return 0 if SECRET else 2

    data = get_json("/nowplaying")
    connected = bool(data.get("hasSession"))
    volume = data.get("volume")
    maxvol = data.get("maxVolume") or 100
    playing = bool(data.get("isPlaying"))
    artist = data.get("artist") or ""
    title = data.get("title") or ""
    track = " - ".join(x for x in (artist, title) if x)

    if cmd == "status":
        print(json.dumps({
            "connected": connected,
            "playing": playing,
            "track": track,
            "client": data.get("clientLabel") or data.get("clientPackage") or "",
            "volume": volume if volume is not None else 0,
            "volume_min": 0,
            "volume_max": maxvol,
        }, ensure_ascii=False))
        return 0

    if cmd == "volume_get":
        print(volume if volume is not None else 0)
        return 0

    print("ERR: unknown command %s" % cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
