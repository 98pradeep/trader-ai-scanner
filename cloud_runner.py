import json
import os
import sys
import time
import types
from pathlib import Path
os.chdir(Path(__file__).resolve().parent)
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import streamlit
except ImportError:
    st = types.ModuleType('streamlit')
    st.cache_data = lambda *a, **k: a[0] if a and callable(a[0]) else lambda f: f
    st.session_state = {}
    st.__getattr__ = lambda name: lambda *a, **k: None
    sys.modules['streamlit'] = st

def main():
    if not os.getenv('NTFY_TOPIC'):
        print('NTFY_TOPIC is not set. Add it as a repository secret (Settings > Secrets and variables > Actions).')
        sys.exit(1)
    data = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
    data.mkdir(exist_ok=True)
    budget_file = data / 'budget.json'
    try:
        b = json.loads(budget_file.read_text())
    except Exception:
        b = {'account': 255.0, 'risk_pct': 1.0, 'max_daily_loss_pct': 3.0, 'max_trades_per_day': 3, 'min_reward_risk': 1.5, 'skip_first_min': 15, 'skip_last_min': 15}
    b['account'] = float(os.getenv('ACCOUNT') or b['account'])
    b['risk_pct'] = float(os.getenv('RISK_PCT') or b['risk_pct'])
    budget_file.write_text(json.dumps(b, indent=1))
    for (key, default) in (('TIMEFRAME', '5m'), ('FRACTIONAL', 'true'), ('CHECKS_PER_SCAN', '120'), ('EVERY_MIN', '5')):
        if not os.environ.get(key):
            os.environ[key] = default
    if os.getenv('RH_KEY', '').strip():
        tmp = Path(os.getenv('RUNNER_TEMP') or '/tmp')
        os.environ.setdefault('ROBINHOOD_AUTH_FILE', str(tmp / 'rh_auth.json'))
        os.environ.setdefault('ROBINHOOD_SNAP_FILE', str(tmp / 'rh_snapshot.json'))
    import notifier
    if '--loop' in sys.argv:
        loop(notifier)
    else:
        once(notifier)

def once(notifier, force=False):
    cfg = notifier.load_cfg()
    out = notifier.check_once(cfg, force=force)
    print(time.strftime('%H:%M:%S'), out.get('note'), flush=True)
    for e in out.get('new', []):
        print('   sent:', e['title'], flush=True)

def loop(notifier):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    (ny, started) = (ZoneInfo('America/New_York'), time.time())
    every = int(os.environ.get('EVERY_MIN', '5')) * 60
    while time.time() - started < 345 * 60:
        now = datetime.now(ny)
        mins = now.hour * 60 + now.minute
        if now.weekday() >= 5 or mins >= 16 * 60 + 5:
            once(notifier)
            print('Market closed for today. Stopping.', flush=True)
            return
        if mins < 9 * 60 + 25:
            once(notifier)
            time.sleep(min(300, (9 * 60 + 25 - mins) * 60))
            continue
        once(notifier, force=True)
        wait = every - time.time() % every
        time.sleep(wait + every if wait < 30 else wait)
    print("Reached GitHub's time limit for one run.", flush=True)
    start_next_run()

def start_next_run():
    (tok, repo) = (os.environ.get('GITHUB_TOKEN'), os.environ.get('GITHUB_REPOSITORY'))
    if not tok or not repo:
        print("Can't start the next run myself (no GITHUB_TOKEN); the hourly backup will.", flush=True)
        return
    import requests
    try:
        r = requests.post(f'https://api.github.com/repos/{repo}/actions/workflows/scanner.yml/dispatches', headers={'Authorization': f'Bearer {tok}', 'Accept': 'application/vnd.github+json'}, json={'ref': 'main'}, timeout=20)
        print('Started the next run:', 'OK' if r.status_code == 204 else f'HTTP {r.status_code} {r.text[:200]}', flush=True)
    except Exception as e:
        print("Couldn't start the next run:", e, flush=True)
if __name__ == '__main__':
    main()
