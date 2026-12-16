# SPDX-License-Identifier: GPL-2.0-or-later
"""One request inside the unprivileged, network-disconnected Linux guest."""
import json
import os
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent


def send(message):
    # Encode Unicode directly so a long document and PNG fit together.
    packet = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.buffer.write(packet.encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def receive(maximum):
    header = sys.stdin.buffer.readline(65536)
    if not header.endswith(b"\n"):
        raise ValueError("Incomplete browser transfer.")
    meta = json.loads(header)
    size = meta.pop("size")
    if type(size) is not int or not 0 <= size <= maximum:
        raise ValueError("Invalid browser resource size.")
    body = sys.stdin.buffer.read(size)
    if len(body) != size:
        raise ValueError("Incomplete browser transfer.")
    return meta, body


def asset(url, kind):
    if not isinstance(url, str) or len(url) > 2048:
        return None
    send({"asset": url, "kind": kind})
    meta, body = receive(2 * 1024 * 1024)
    if "media" not in meta:
        return None
    return meta["media"], meta["charset"], body


def render(meta, body):
    if meta["media"] == "application/pdf":
        from browser_pdf import render_pdf
        data = render_pdf(body, meta["pdf_page"], meta["screenshot"])
        return dict(data, expanded=0, scroll_y=0, document_height=0, viewport_height=0, links=[])
    from browser_chromium import render_html
    content = render_html(
        executable="/usr/lib/chromium/chromium-headless-shell", url=meta["url"],
        media=meta["media"], charset=meta["charset"], body=body,
        dom_script=(HERE / "browser_dom.js").read_text(encoding="utf-8"),
        get_asset=asset, expand=meta["expand"], scroll=meta["scroll"], screenshot=meta["screenshot"],
        reveal=meta.get("reveal", []), wait=meta.get("wait", 0), focus=meta.get("focus", ""))
    return dict(content, page_number=None, page_count=None)


def main():
    sys.path.insert(0, str(HERE))
    if (sys.platform != "linux" or os.geteuid() == 0
            or set(os.listdir("/sys/class/net")) != {"lo"}
            or not os.statvfs("/").f_flag & os.ST_RDONLY):
        raise ValueError("The browser environment is unavailable.")
    os.umask(0o077)
    Path("/tmp/profile").mkdir(mode=0o700)
    send({"ready": 1})
    meta, body = receive(12 * 1024 * 1024)
    send({"result": render(meta, body)})


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        send({"error": str(exc)[:200]})
    except Exception:
        send({"error": "The isolated renderer stopped."})
