from __future__ import annotations
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
DATA = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
DATA.mkdir(exist_ok=True)
FILE = DATA / 'bot10.json'
NY = ZoneInfo('America/New_York')
START = 10.0
MAX_TRADES_DAY = 3
DAY_LOSS_STOP = 0.03

def _cost(price):
    try:
        import meta
        return meta.cost_pct(price) / 100
    except Exception:
        return 0.003 if price < 2 else 0.002 if price < 5 else 0.001 if price < 20 else 0.0005

def load():
    try:
        return json.loads(FILE.read_text())
    except Exception:
        return {'start': START, 'cash': START, 'open': None, 'trades': [], 'started': None, 'spy_start': None}

def save(s):
    FILE.write_text(json.dumps(s, indent=1))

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
    gross = p['qty'] * price
    cash = gross * (1 - _cost(price))
    pnl = cash - p['spent']
    t = dict(p, exit=round(price, 4), closed=now.isoformat(timespec='seconds'), why=why, pnl=round(pnl, 4), pct=round(pnl / p['spent'] * 100, 2))
    s['trades'].append(t)
    s['cash'] = round(cash, 4)
    s['open'] = None
    return t

def step(buys, now=None, loader=None):
    now = now or datetime.now(NY)
    s = load()
    ev = []
    mins = now.hour * 60 + now.minute
    if not s.get('started'):
        s['started'] = now.isoformat(timespec='seconds')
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
        if bars is not None and len(bars):
            for (ts, b) in bars.iterrows():
                if float(b['low']) <= p['stop']:
                    done = (min(float(b['open']), p['stop']), 'stop hit')
                    break
                if float(b['high']) >= p['target']:
                    done = (max(p['target'], 0), 'target hit')
                    break
            if not done and mins >= 15 * 60 + 50:
                done = (float(bars['close'].iloc[-1]), '3:50 pm day-trade exit')
        elif mins >= 15 * 60 + 55:
            done = (p['entry'], 'end of day (no data)')
        if done:
            t = _close(s, done[0], done[1], now)
            ev.append({'key': f"BOT10:SELL:{t['id']}", 'kind': 'BOT10', 'ticker': t['ticker'], 'tags': ['robot'], 'title': f"🤖 Virtual $10: sold {t['ticker']} ({t['why']}) {('+' if t['pnl'] >= 0 else '')}{_m(t['pnl'])}", 'body': f"Bought {t['qty']:.4f} at {t['entry']:.4f}, sold at {t['exit']:.4f} ({t['pct']:+.2f}% after costs). Virtual balance now {_m(s['cash'])} (started with {_m(s['start'])}). No real money involved."})
    today = now.strftime('%Y-%m-%d')
    todays = [t for t in s['trades'] if t['opened'][:10] == today]
    day_pnl = sum((t['pnl'] for t in todays))
    can = not s.get('open') and 575 <= mins < 15 * 60 + 30 and (len(todays) < MAX_TRADES_DAY) and (day_pnl > -DAY_LOSS_STOP * s['start']) and (s['cash'] > 0.5)
    if can:
        for e in buys:
            pl = e.get('plan') or {}
            (entry, stop, target) = (float(pl.get('entry', 0)), float(pl.get('stop', 0)), float(pl.get('target', 0)))
            if not (entry > stop > 0 and target > entry):
                continue
            if any((t['ticker'] == e['ticker'] for t in todays)):
                continue
            fill = entry * (1 + _cost(entry))
            qty = round(s['cash'] / fill, 6)
            s['open'] = {'id': f"{e['ticker']}-{now:%m%d%H%M}", 'ticker': e['ticker'], 'qty': qty, 'entry': round(entry, 4), 'stop': round(stop, 4), 'target': round(target, 4), 'spent': round(s['cash'], 4), 'opened': now.isoformat(timespec='seconds')}
            s['cash'] = 0.0
            ev.append({'key': f"BOT10:BUY:{s['open']['id']}", 'kind': 'BOT10', 'ticker': e['ticker'], 'tags': ['robot'], 'title': f"🤖 Virtual $10: bought {e['ticker']} at {entry:.4f}", 'body': f"{qty:.4f} shares with the whole virtual balance ({_m(s['open']['spent'])}). Stop {stop:.4f}, target {target:.4f}, out by 3:50 pm at the latest. Paper trade: no real money."})
            break
    save(s)
    return ev

def summary(loader=None):
    s = load()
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
    spy = None
    if s.get('spy_start'):
        try:
            df = (loader or __import__('engine').load_prices)('SPY', '1d', '5m')
            spy = (float(df['close'].iloc[-1]) / s['spy_start'] - 1) * 100
        except Exception:
            pass
    return {'start': s['start'], 'value': round(value, 4), 'ret': round((value / s['start'] - 1) * 100, 2), 'n': len(tr), 'win': round(len(wins) / len(tr) * 100) if tr else 0, 'open': p, 'spy': round(spy, 2) if spy is not None else None, 'started': s.get('started'), 'last': tr[-5:][::-1]}

def report_md():
    x = summary()
    if not x['started']:
        return '### 🤖 Virtual $10 account\nNot started yet: it takes its first trade on the next BUY alert during market hours.'
    out = [f"### 🤖 Trader AI's virtual $10 (since {x['started'][:10]})", f"**Value now {_m(x['value'])}** ({x['ret']:+.2f}%) · {x['n']} trades · {x['win']}% winners" + (f" · holding SPY instead: {x['spy']:+.2f}%" if x['spy'] is not None else '')]
    if x['open']:
        o = x['open']
        out.append(f"Open: {o['ticker']} {o['qty']:.4f} sh @ {o['entry']:.4f} (stop {o['stop']:.4f}, target {o['target']:.4f})")
    if x['last']:
        out += ['| Stock | In | Out | Result | Why |', '|---|---|---|---|---|']
        out += [f"| {t['ticker']} | {t['entry']:.4f} | {t['exit']:.4f} | {_m(t['pnl'])} ({t['pct']:+.2f}%) | {t['why']} |" for t in x['last']]
    out.append('*Paper trading with real prices and estimated costs. No real money, no real orders.*')
    return '\n'.join(out).replace('$', '\\$')
