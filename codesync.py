"""codesync.py - your Mac keeps the cloud copy of Trader AI up to date by itself (no GitHub upload needed).

Mac:   publish()  seals the app's updated code files with your private key (the same one the cloud uses to read
                  Robinhood: GitHub secret RH_KEY) and posts them to your private <topic>-code channel.
Cloud: apply()    at the start of every run: fetches the newest sealed bundle, checks the seal (anything not sealed
                  with your key is ignored), keeps a copy in the scanner's memory (the channel forgets after 12 h) and
                  installs each file ONLY if the cloud's copy is still the one the bundle was made from. A file that was
                  changed on GitHub later is left alone, so a newer upload always wins.
Research and paper trading only. Nothing here places orders.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import secretbox

DATA = Path(os.getenv("TRADER_DATA_DIR", "trader_data"))
DATA.mkdir(exist_ok=True)
BUNDLE = DATA / "code_bundle.enc"
NTFY = "https://ntfy.sh"
HERE = Path(__file__).resolve().parent


def blob_sha(b: bytes) -> str:
    """Git's id for a file's content (what GitHub shows), so we can tell which version a file is."""
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def _topic():
    t = os.getenv("NTFY_TOPIC")
    if not t:
        try:
            t = json.loads((DATA / "notify.json").read_text()).get("phone_topic")
        except Exception:
            t = None
    return f"{t}-code" if t else None


def publish(names, base, key=None, note=""):
    """Mac: seal and send these files. base = {file name: git blob id of the cloud's current copy (None = new)}."""
    import requests
    import rhcloud
    key = key or rhcloud.mac_key()
    if not key:
        raise RuntimeError("no cloud key on this Mac (Robinhood tab > Read Robinhood from the cloud)")
    files = {n: (HERE / n).read_text() for n in names}
    obj = {"kind": "code", "ts": time.time(), "files": files, "base": {n: base.get(n) for n in names}, "note": note}
    body = secretbox.seal(key, obj)
    r = requests.post(f"{NTFY}/{_topic()}", data=body.encode(), headers={"Title": "code", "Filename": "code.txt"},
                      timeout=60)
    r.raise_for_status()
    return {"files": len(files), "bytes": len(body)}


def _fetch_newest(key):
    import requests
    t = _topic()
    if not t:
        return None
    r = requests.get(f"{NTFY}/{t}/json", params={"poll": "1", "since": "12h"}, timeout=20)
    r.raise_for_status()
    best = None
    for line in r.text.splitlines():
        try:
            m = json.loads(line)
            if m.get("event") != "message" or m.get("title") != "code":
                continue
            txt = m.get("message") or ""
            if m.get("attachment", {}).get("url") and not txt.startswith("SB1."):
                a = requests.get(m["attachment"]["url"], timeout=60)
                if a.status_code != 200:
                    continue
                txt = a.text
            d = secretbox.unseal(key, txt)                  # raises if not sealed with YOUR key
            if isinstance(d, dict) and d.get("kind") == "code" and (best is None or d["ts"] > best[0]["ts"]):
                best = (d, txt)
        except Exception:
            continue
    return best


def apply(key=None, log=print):
    """Cloud: install the newest sealed bundle. Returns the list of files that changed."""
    key = key or os.getenv("RH_KEY", "").strip()
    if not key:
        return []
    try:
        secretbox._raw(key)
    except Exception:
        return []
    cur = None
    if BUNDLE.exists():
        try:
            cur = secretbox.unseal(key, BUNDLE.read_text())
        except Exception:
            cur = None
    try:
        new = _fetch_newest(key)
        if new and (cur is None or new[0]["ts"] > cur.get("ts", 0)):
            BUNDLE.write_text(new[1])
            cur = new[0]
    except Exception as e:
        log(f"code sync: channel not reachable ({type(e).__name__}); using the saved bundle")
    if not cur:
        return []
    changed, kept = [], []
    for name, text in cur.get("files", {}).items():
        p = HERE / name
        if p.resolve().parent != HERE or not name.endswith(".py"):
            continue                                       # only the app's own .py files, nothing else
        new_b = text.encode()
        have = p.read_bytes() if p.exists() else None
        have_sha = blob_sha(have) if have is not None else None
        if have_sha == blob_sha(new_b):
            continue
        if have_sha == cur.get("base", {}).get(name):
            p.write_bytes(new_b)
            changed.append(name)
        else:
            kept.append(name)
    if kept:
        log("code sync: newer GitHub copies kept for " + ", ".join(kept))
    return changed
