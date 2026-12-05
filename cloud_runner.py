"""cloud_runner.py - one scan of Trader AI, for running in the cloud (GitHub Actions) while your Mac is off.

It reads your phone commands (bought / sold / stop / list), watches the stocks you own for exits, scans the whole
US market for BUY setups, and sends everything to your iPhone through ntfy. It needs no screen and no API key.

Settings come from environment variables (GitHub secrets / variables):
  NTFY_TOPIC (required, secret)  your private phone channel name, the same one the app shows
  ACCOUNT, RISK_PCT              money you trade with and % max loss per trade (default 255 and 1)
  TIMEFRAME                      5m / 15m / 1h (default 5m)
  CHECKS_PER_SCAN                charts fully read per scan (default 120)
  FRACTIONAL                     true if your broker allows fractional shares (default true)
Research and PAPER trading only. Nothing here places orders.
"""
import json
import os
import sys
import time
import types
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:                                   # the cloud doesn't need the web app, so a tiny stand-in is enough
    import streamlit  # noqa: F401
except ImportError:
    st = types.ModuleType("streamlit")
    st.cache_data = lambda *a, **k: a[0] if a and callable(a[0]) else (lambda f: f)
    st.session_state = {}
    st.__getattr__ = lambda name: (lambda *a, **k: None)
    sys.modules["streamlit"] = st


def main():
    if not os.getenv("NTFY_TOPIC"):
        print("NTFY_TOPIC is not set. Add it as a repository secret (Settings > Secrets and variables > Actions).")
        sys.exit(1)
    data = Path(os.getenv("TRADER_DATA_DIR", "trader_data"))
    data.mkdir(exist_ok=True)
    budget_file = data / "budget.json"
    try:
        b = json.loads(budget_file.read_text())
    except Exception:
        b = {"account": 255.0, "risk_pct": 1.0, "max_daily_loss_pct": 3.0, "max_trades_per_day": 3, "min_reward_risk": 1.5,
             "skip_first_min": 15, "skip_last_min": 15}
    b["account"] = float(os.getenv("ACCOUNT") or b["account"])
    b["risk_pct"] = float(os.getenv("RISK_PCT") or b["risk_pct"])
    budget_file.write_text(json.dumps(b, indent=1))
    for key, default in (("TIMEFRAME", "5m"), ("FRACTIONAL", "true"), ("CHECKS_PER_SCAN", "120"), ("EVERY_MIN", "5")):
        if not os.environ.get(key):            # empty GitHub variables arrive as ""
            os.environ[key] = default

    if os.getenv("RH_KEY", "").strip():            # Robinhood read-only pass: unlocked only in this runner's temp folder,
        tmp = Path(os.getenv("RUNNER_TEMP") or "/tmp")  # never saved unencrypted in GitHub's cache
        os.environ.setdefault("ROBINHOOD_AUTH_FILE", str(tmp / "rh_auth.json"))
        os.environ.setdefault("ROBINHOOD_SNAP_FILE", str(tmp / "rh_snapshot.json"))
    if os.getenv("RH_KEY", "").strip() and not os.getenv("CODESYNC_DONE"):
        try:                                       # updates sent by your Mac (sealed with your key): install, restart
            import codesync
            done = codesync.apply()
            if done:
                print("Updated from your Mac: " + ", ".join(done), flush=True)
                os.environ["CODESYNC_DONE"] = "1"
                os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception as e:
            print(f"code sync skipped: {type(e).__name__}: {e}", flush=True)
    import notifier
    if "--loop" in sys.argv:
        loop(notifier)
    else:
        once(notifier)


def once(notifier, force=False):
    cfg = notifier.load_cfg()
    out = notifier.check_once(cfg, force=force)
    print(time.strftime("%H:%M:%S"), out.get("note"), flush=True)
    for e in out.get("new", []):
        print("   sent:", e["title"], flush=True)


def loop(notifier):
    """The US market now trades 23 hours a day (Sunday 9 pm - Friday 8 pm New York, with an 8-9 pm pause each
    evening). One run stays up through every session and scans by itself: every 5 minutes in regular hours, every
    10 in pre-market / after-hours, every 15 overnight. The nightly learning runs in the pause. Weekends and holidays:
    read phone commands and stop. Before GitHub's 6-hour limit a run starts its own replacement."""
    import sessions as SS
    started = time.time()
    while time.time() - started < 345 * 60:
        s = SS.session()
        if s in ("closed", "pause"):
            once(notifier)                     # phone commands; in the pause: the nightly training and exams
            wait = SS.seconds_to_next_open()
            if s == "closed" and wait > 50 * 60:
                print(f"{SS.status_line()}. Stopping; the hourly timer starts the next run.", flush=True)
                return
            time.sleep(max(30, min(wait, 300)))
            continue
        once(notifier, force=True)
        every = (int(os.environ.get("EVERY_MIN", "5")) if s == "regular" else SS.PROFILE[s]["every_min"]) * 60
        wait = every - (time.time() % every)   # wake on the next 5 / 10 / 15-minute mark
        time.sleep(wait + every if wait < 30 else wait)
    print("Reached GitHub's time limit for one run.", flush=True)
    start_next_run()


def start_next_run():
    """Ask GitHub to start a fresh run right away, so scanning continues through the 23-hour day."""
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not tok or not repo:
        print("Can't start the next run myself (no GITHUB_TOKEN); the hourly backup will.", flush=True)
        return
    import requests
    try:
        r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/scanner.yml/dispatches",
                          headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                          json={"ref": "main"}, timeout=20)
        print("Started the next run:", "OK" if r.status_code == 204 else f"HTTP {r.status_code} {r.text[:200]}", flush=True)
    except Exception as e:
        print("Couldn't start the next run:", e, flush=True)


if __name__ == "__main__":
    main()
