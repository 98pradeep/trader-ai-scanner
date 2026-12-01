from __future__ import annotations
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
DATA = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
DATA.mkdir(exist_ok=True)
NY = ZoneInfo('America/New_York')
START = 10.0
MAX_TRADES_DAY = 3
DAY_LOSS_STOP = 0.03
ACCOUNTS = {'main': {'file': 'bot10.json', 'name': '🤖 Trader AI $10', 'short': 'Trader AI', 'desc': 'takes the first BUY alert that passes all the safety filters'}, 'playbook': {'file': 'bot10_playbook.json', 'name': '🧠 Playbook $10', 'short': 'Playbook', 'desc': 'only BUY alerts that fit your playbook (learned from your trades); stops for the day after a loss'}}
FILE = DATA / ACCOUNTS['main']['file']

def _file(acct):
    return DATA / ACCOUNTS[acct]['file']

def _cost(price):
    try:
        import meta
        return meta.cost_pct(price) / 100
    except Exception:
        return 0.003 if price < 2 else 0.002 if price < 5 else 0.001 if price < 20 else 0.0005

def _blank():
    return {'start': START, 'cash': START, 'open': None, 'trades': [], 'started': None, 'spy_start': None}

def _migrate_autobot(s):
    f = DATA / 'autobot.json'
    try:
        a = json.loads(f.read_text())
    except Exception:
        return s
    if a.get('migrated') or len(a.get('closed', [])) < max(1, len(s['trades'])):
        return s
    tr = []
    for c in a['closed']:
        tr.append({'id': f"{c['ticker']}-{c['opened'][5:16].replace('-', '').replace('T', '').replace(':', '')}", 'ticker': c['ticker'], 'qty': c['shares'], 'entry': round(c.get('signal', c['entry']), 4), 'stop': c['stop'], 'target': c['target'], 'spent': round(c['cash_in'], 4), 'opened': c['opened'], 'exit': c['exit'], 'closed': c['closed'], 'why': c['why'], 'pnl': round(c['pnl'], 4), 'pct': round(c['pnl'] / c['cash_in'] * 100, 2) if c.get('cash_in') else 0})
    o = a.get('open')
    s = {'start': a.get('start', START), 'cash': round(a['cash'], 4), 'trades': tr, 'started': a.get('started'), 'spy_start': s.get('spy_start'), 'open': {'id': f"{o['ticker']}-mig", 'ticker': o['ticker'], 'qty': o['shares'], 'entry': o.get('signal', o['entry']), 'stop': o['stop'], 'target': o['target'], 'spent': o['cash_in'], 'opened': o['opened']} if o else None}
    a['migrated'] = True
    f.write_text(json.dumps(a, indent=1))
    return s

def load(acct='main'):
    try:
        s = json.loads(_file(acct).read_text())
    except Exception:
        s = _blank()
    if acct == 'main':
        n0 = len(s['trades'])
        s = _migrate_autobot(s)
        if len(s['trades']) != n0:
            save(s, acct)
    return s

def save(s, acct='main'):
    _file(acct).write_text(json.dumps(s, indent=1))

def _m(x):
    return ('-' if x < 0 else '') + f'${abs(x):,.2f}'

def _bars_after(ticker, since_iso, loader=None):
    import engine as E
    import pandas as pd
    loader = loader or E.load_prices
    df = E.drop_partial(loader(ticker, '1d', '5m'), '5m')
    t0 = pd.Timestamp(since_iso)
    if df.index.tz is not None:
        t0 = t0.tz_convert(df.index.tz) if t0.tzinfo else t0.tz_localize(df.index.tz)
    return df[df.index > t0]

def _close(s, price, why, now):
    p = s['open']
    cash = p['qty'] * price * (1 - _cost(price))
    pnl = cash - p['spent']
    t = dict(p, exit=round(price, 4), closed=now.isoformat(timespec='seconds'), why=why, pnl=round(pnl, 4), pct=round(pnl / p['spent'] * 100, 2))
    s['trades'].append(t)
    s['cash'] = round(cash, 4)
    s['open'] = None
    return t

def _fits_playbook(e):
    try:
        import mistakes
        note = mistakes.alert_note(e['ticker'], float(e['plan']['entry']))
        return not note.startswith('🧠 ⚠️')
    except Exception:
        return True

def step(buys, now=None, loader=None, acct='main'):
    now = now or datetime.now(NY)
    s = load(acct)
    (ev, nm) = ([], ACCOUNTS[acct]['name'])
    tag = 'BOT10' if acct == 'main' else f'BOT10{acct.upper()}'
    mins = now.hour * 60 + now.minute
    if not s.get('started'):
        s['started'] = now.isoformat(timespec='seconds')
    if not s.get('spy_start'):
        try:
            df = (loader or __import__('engine').load_prices)('SPY', '1d', '5m')
            s['spy_start'] = float(df['close'].iloc[-1])
        except Exception:
            pass
    p = s.get('open')
    if p:
        try:
            bars = _bars_after(p['ticker'], p['opened'], loader)
        except Exception:
            bars = None
        done = None
        day_over = now.date() > datetime.fromisoformat(p['opened']).date()
        if bars is not None and len(bars):
            for (ts, b) in bars.iterrows():
                if float(b['low']) <= p['stop']:
                    done = (min(float(b['open']), p['stop']), 'stop hit')
                    break
                if float(b['high']) >= p['target']:
                    done = (p['target'], 'target hit')
                    break
            if not done and (mins >= 15 * 60 + 50 or day_over):
                done = (float(bars['close'].iloc[-1]), '3:50 pm day-trade exit')
        elif mins >= 15 * 60 + 55 or day_over:
            done = (p['entry'], 'end of day (no data)')
        if done:
            t = _close(s, done[0], done[1], now)
            ev.append({'key': f"{tag}:SELL:{t['id']}", 'kind': 'BOT10', 'ticker': t['ticker'], 'tags': ['robot'], 'title': f"{nm}: sold {t['ticker']} ({t['why']}) {('+' if t['pnl'] >= 0 else '')}{_m(t['pnl'])}", 'body': f"Bought {t['qty']:.4f} at {t['entry']:.4f}, sold at {t['exit']:.4f} ({t['pct']:+.2f}% after costs). Virtual balance now {_m(s['cash'])} (started with {_m(s['start'])}). No real money involved."})
    today = now.strftime('%Y-%m-%d')
    todays = [t for t in s['trades'] if t['opened'][:10] == today]
    day_pnl = sum((t['pnl'] for t in todays))
    can = not s.get('open') and 575 <= mins < 15 * 60 + 30 and (len(todays) < MAX_TRADES_DAY) and (day_pnl > -DAY_LOSS_STOP * s['start']) and (s['cash'] > 0.5)
    if acct == 'playbook' and any((t['pnl'] < 0 for t in todays)):
        can = False
    if can:
        for e in buys:
            pl = e.get('plan') or {}
            (entry, stop, target) = (float(pl.get('entry', 0)), float(pl.get('stop', 0)), float(pl.get('target', 0)))
            if not (entry > stop > 0 and target > entry):
                continue
            if any((t['ticker'] == e['ticker'] for t in todays)):
                continue
            if acct == 'playbook' and (not _fits_playbook(e)):
                continue
            qty = round(s['cash'] / (entry * (1 + _cost(entry))), 6)
            s['open'] = {'id': f"{e['ticker']}-{now:%m%d%H%M}", 'ticker': e['ticker'], 'qty': qty, 'entry': round(entry, 4), 'stop': round(stop, 4), 'target': round(target, 4), 'spent': round(s['cash'], 4), 'opened': now.isoformat(timespec='seconds')}
            s['cash'] = 0.0
            ev.append({'key': f"{tag}:BUY:{s['open']['id']}", 'kind': 'BOT10', 'ticker': e['ticker'], 'tags': ['robot'], 'title': f"{nm}: bought {e['ticker']} at {entry:.4f}", 'body': f"{qty:.4f} shares with the whole virtual balance ({_m(s['open']['spent'])}). Stop {stop:.4f}, target {target:.4f}, out by 3:50 pm at the latest. Paper trade: no real money."})
            break
    save(s, acct)
    return ev

def step_all(buys, now=None, loader=None):
    ev = []
    for a in ACCOUNTS:
        try:
            ev += step(buys, now, loader, a)
        except Exception:
            pass
    return ev

def summary(loader=None, acct='main'):
    s = load(acct)
    tr = s['trades']
    value = s['cash']
    p = s.get('open')
    if p:
        try:
            df = (loader or __import__('engine').load_prices)(p['ticker'], '1d', '5m')
            value = p['qty'] * float(df['close'].iloc[-1]) * (1 - _cost(p['entry']))
        except Exception:
            value = p['spent']
    wins = [t for t in tr if t['pnl'] > 0]
    losses = [t for t in tr if t['pnl'] <= 0]
    spy = None
    if s.get('spy_start'):
        try:
            df = (loader or __import__('engine').load_prices)('SPY', '1d', '5m')
            spy = (float(df['close'].iloc[-1]) / s['spy_start'] - 1) * 100
        except Exception:
            pass
    today = datetime.now(NY).strftime('%Y-%m-%d')
    (eq, v) = ([[(s.get('started') or '')[:10], s['start']]], s['start'])
    for t in tr:
        v += t['pnl']
        eq.append([t['closed'][:16].replace('T', ' '), round(v, 4)])
    return {'acct': acct, 'name': ACCOUNTS[acct]['name'], 'desc': ACCOUNTS[acct]['desc'], 'start': s['start'], 'value': round(value, 4), 'ret': round((value / s['start'] - 1) * 100, 2), 'n': len(tr), 'win': round(len(wins) / len(tr) * 100) if tr else 0, 'open': p, 'spy': round(spy, 2) if spy is not None else None, 'started': s.get('started'), 'last': tr[-5:][::-1], 'trades': tr, 'today': round(sum((t['pnl'] for t in tr if t['closed'][:10] == today)), 4), 'today_n': sum((1 for t in tr if t['closed'][:10] == today)), 'avg_win': round(sum((t['pnl'] for t in wins)) / len(wins), 4) if wins else 0, 'avg_loss': round(sum((t['pnl'] for t in losses)) / len(losses), 4) if losses else 0, 'pf': round(sum((t['pnl'] for t in wins)) / -sum((t['pnl'] for t in losses)), 2) if losses and sum((t['pnl'] for t in losses)) < 0 else None, 'best': max(tr, key=lambda t: t['pnl']) if tr else None, 'worst': min(tr, key=lambda t: t['pnl']) if tr else None, 'equity': eq}

def compact(acct='main', loader=None):
    x = summary(loader, acct)
    o = x['open']
    return {'acct': acct, 'name': x['name'], 'desc': x['desc'], 'v': x['value'], 'ret': x['ret'], 'n': x['n'], 'win': x['win'], 'spy': x['spy'], 'since': (x['started'] or '')[:10], 'today': x['today'], 'today_n': x['today_n'], 'pf': x['pf'], 'aw': x['avg_win'], 'al': x['avg_loss'], 'open': {'ticker': o['ticker'], 'qty': o['qty'], 'entry': o['entry'], 'stop': o['stop'], 'target': o['target']} if o else None, 'eq': [[d, round(v, 3)] for (d, v) in x['equity'][-60:]], 'tr': [[t['closed'][5:16].replace('T', ' '), t['ticker'], round(t['pnl'], 3), t['pct'], t['why']] for t in x['trades'][-30:][::-1]]}

def remote(cfg=None):
    import requests
    cfg = cfg or json.loads((DATA / 'notify.json').read_text())
    r = requests.get(f"https://ntfy.sh/{cfg['phone_topic']}-dash/json", params={'poll': '1', 'since': '48h'}, timeout=15)
    r.raise_for_status()
    out = {}
    for line in r.text.splitlines():
        try:
            m = json.loads(line)
            if m.get('title') in ('dash:bot10', 'dash:bot10pb'):
                d = json.loads(m['message'])
                if 'acct' in d:
                    d['_t'] = m['time']
                    out[d['acct']] = d
        except Exception:
            continue
    return out

def report_md(acct='main'):
    x = summary(acct=acct)
    if not x['started']:
        return f"### {x['name']}\nNot started yet: it takes its first trade on the next BUY alert during market hours."
    out = [f"### {x['name']} (since {x['started'][:10]})", f"**Value now {_m(x['value'])}** ({x['ret']:+.2f}%) · {x['n']} trades · {x['win']}% winners" + (f" · holding SPY instead: {x['spy']:+.2f}%" if x['spy'] is not None else '')]
    if x['open']:
        o = x['open']
        out.append(f"Open: {o['ticker']} {o['qty']:.4f} sh @ {o['entry']:.4f} (stop {o['stop']:.4f}, target {o['target']:.4f})")
    if x['last']:
        out += ['| Stock | In | Out | Result | Why |', '|---|---|---|---|---|']
        out += [f"| {t['ticker']} | {t['entry']:.4f} | {t['exit']:.4f} | {_m(t['pnl'])} ({t['pct']:+.2f}%) | {t['why']} |" for t in x['last']]
    out.append('*Paper trading with real prices and estimated costs. No real money, no real orders.*')
    return '\n'.join(out).replace('$', '\\$')
