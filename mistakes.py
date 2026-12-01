import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
DATA = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
DATA.mkdir(exist_ok=True)
RULES = DATA / 'my_rules.json'
NY = ZoneInfo('America/New_York')
MIN_N = 3
CLEAR_N = 6
K = 3
FEATURES = {'chased': ('Chasing', 'bought more than 2.5 ATR above VWAP', "Don't chase: wait for a pullback toward VWAP before buying.", 'Your momentum entries above VWAP work.'), 'below_vwap': ('Below VWAP', 'bought below VWAP (sellers in control)', 'Only buy above VWAP.', ''), 'thin_volume': ('Thin volume', 'volume under 1x normal', 'Skip stocks trading on thin volume (under 1x normal).', ''), 'downtrend': ('Down-trend', 'trend was down', "Don't buy into a down-trend.", ''), 'overbought': ('Overbought', 'RSI over 75', "Don't buy a spike (RSI over 75).", ''), 'edge_minutes': ('First/last 15 min', 'bought in the first or last 15 minutes', "Don't trade the first or last 15 minutes.", ''), 'red_market': ('Red market', 'the whole market was falling', 'Sit out when the market mood is red.', ''), 'ai_agreed': ('Trader AI agreed', 'Trader AI had a BUY on it', '', 'Your trades work best when Trader AI also has a BUY: prefer those.'), 'ai_disagreed': ('Without Trader AI', 'Trader AI did NOT have a BUY', 'Trade only stocks Trader AI also has a BUY on.', ''), 'rebuy': ('Re-buying', 'bought the same stock again the same day', "One shot per stock per day: no re-buys after you've sold it.", ''), 'rebuy_higher': ('Buying back higher', 're-bought higher than you just sold', "Never buy back higher than you just sold: that's chasing.", ''), 'after_loss': ('After a loss', 'bought after already losing earlier that day', 'After a losing trade, stop for the day (cool-down).', ''), 'overtrading': ('4th+ trade of the day', 'your 4th or later trade that day', 'Max 3 trades a day.', ''), 'big_size': ('Too big', 'risked more than 1.5x your per-trade limit', 'Size every trade so the stop costs at most your 1% limit.', ''), 'held_long': ('Held over 1 hour', 'held more than an hour (day trade)', "Day trades: if it hasn't worked in 60 minutes, sell.", 'Patience pays: your trades held over an hour do well.'), 'quick_flip': ('Quick flips', 'sold within 15 minutes', 'Your very quick flips lose: give trades room to reach the target.', 'Your quick flips (under 15 min) work.')}
TIME_BUCKETS = ['9:30-10:00', '10:00-11:30', '11:30-1:30', '1:30-4:00']
PRICE_BUCKETS = ['under $0.50', '$0.50-$1', '$1-$5', '$5+']

def _ts(s):
    import mytrades
    return mytrades._ts(s)

def _m(x):
    return ('-' if x < 0 else '') + f'${abs(x):,.2f}'

def time_bucket(when):
    t = _ts(when).astimezone(NY)
    mm = t.hour * 60 + t.minute
    return TIME_BUCKETS[0] if mm < 600 else TIME_BUCKETS[1] if mm < 690 else TIME_BUCKETS[2] if mm < 810 else TIME_BUCKETS[3]

def price_bucket(p):
    return PRICE_BUCKETS[0] if p < 0.5 else PRICE_BUCKETS[1] if p < 1 else PRICE_BUCKETS[2] if p < 5 else PRICE_BUCKETS[3]

def _allowed_risk():
    try:
        b = json.loads((DATA / 'budget.json').read_text())
        return b['account'] * b['risk_pct'] / 100
    except Exception:
        return None

def _check_flags(checks, bot):
    c = ' | '.join(checks or []).lower()
    f = {'chased': 'chased' in c, 'below_vwap': 'below vwap' in c, 'thin_volume': 'thin volume' in c, 'downtrend': 'trend was down' in c, 'overbought': 'overbought' in c, 'edge_minutes': 'first or last 15' in c, 'red_market': 'red mood' in c}
    b = (bot or '').lower()
    if b:
        agreed = 'had a buy' in b or 'said buy' in b
        (f['ai_agreed'], f['ai_disagreed']) = (agreed, not agreed)
    return f

def _day(when):
    return _ts(when).astimezone(NY).date()

def describe(trips):
    allowed = _allowed_risk()
    by_open = sorted(trips, key=lambda t: _ts(t['opened']))
    out = []
    for t in trips:
        f = _check_flags(t.get('checks'), t.get('bot'))
        (day, op) = (_day(t['opened']), _ts(t['opened']))
        before = [x for x in by_open if _day(x['opened']) == day and _ts(x['opened']) < op]
        closed_before = [x for x in before if _ts(x['closed']) <= op]
        same = [x for x in closed_before if x['symbol'] == t['symbol']]
        f['rebuy'] = bool(same)
        f['rebuy_higher'] = bool(same) and t['buy'] > max((x['sell'] for x in same)) * 1.005
        f['after_loss'] = any((x['pnl'] < 0 for x in closed_before))
        f['overtrading'] = len({x['buy_id'] or x['opened'] for x in before}) >= 3
        if allowed and t.get('stop') and (t['buy'] > t['stop']):
            f['big_size'] = (t.get('buy_qty') or t['qty']) * (t['buy'] - t['stop']) > 1.5 * allowed
        if t['mins'] < 390:
            f['held_long'] = t['mins'] > 60
            f['quick_flip'] = t['mins'] < 15
        f['time'] = time_bucket(t['opened'])
        f['price'] = price_bucket(t['buy'])
        out.append(dict(t, f=f))
    return out

def _stats(ts):
    n = len(ts)
    P = [t['pnl'] for t in ts]
    return {'n': n, 'win': round(100 * sum((p > 0 for p in P)) / n) if n else 0, 'total': round(sum(P), 2), 'avg': round(sum(P) / n, 2) if n else 0}

def learn(rows=None, save=True):
    import mytrades
    trips = [t for t in mytrades.round_trips(rows) if t['mins'] < 390 * 3]
    out = {'ts': datetime.now(timezone.utc).isoformat(timespec='seconds'), 'n': len(trips), 'mistakes': [], 'strengths': [], 'groups': {}, 'habits': {}, 'playbook': []}
    if len(trips) < MIN_N:
        out['note'] = f'Only {len(trips)} closed trades so far: I need at least {MIN_N} to spot patterns.'
        if save:
            RULES.write_text(json.dumps(out, indent=1))
        return out
    D = describe(trips)
    base = _stats(D)
    out['base'] = base
    mu = base['avg']
    cands = []
    for key in FEATURES:
        yes = [t for t in D if t['f'].get(key) is True]
        no = [t for t in D if t['f'].get(key) is False]
        if len(yes) < MIN_N or len(no) < 2:
            continue
        (s, o) = (_stats(yes), _stats(no))
        shrunk = (s['total'] + K * mu) / (s['n'] + K)
        cands.append((key, key, s, o, shrunk))
    for (dim, buckets) in (('time', TIME_BUCKETS), ('price', PRICE_BUCKETS)):
        for b in buckets:
            yes = [t for t in D if t['f'][dim] == b]
            no = [t for t in D if t['f'][dim] != b]
            if len(yes) < MIN_N:
                continue
            (s, o) = (_stats(yes), _stats(no) if no else None)
            cands.append((f'{dim}:{b}', dim, s, o, (s['total'] + K * mu) / (s['n'] + K)))
    for (key, kind, s, o, shrunk) in cands:
        out['groups'][key] = dict(s, shrunk=round(shrunk, 2), other=o)
        sure = 'clear pattern' if s['n'] >= CLEAR_N else 'early sign'
        (name, what, rule, praise) = _texts(key)
        better_without = o is not None and o['avg'] > s['avg']
        if s['total'] <= -10 and shrunk < min(0, mu) and better_without and rule and (s['win'] <= base['win'] + 5):
            out['mistakes'].append({'key': key, 'name': name, 'what': what, 'rule': rule, 'sure': sure, **s, 'other_avg': o['avg'] if o else None})
        elif s['total'] > 10 and shrunk > max(0, mu) and (s['win'] >= base['win'] + 5) and praise:
            out['strengths'].append({'key': key, 'name': name, 'what': what, 'praise': praise, 'sure': sure, **s, 'other_avg': o['avg'] if o else None})
    out['mistakes'].sort(key=lambda m: m['total'])
    out['strengths'].sort(key=lambda m: -m['total'])
    over = [t for t in D if t.get('R') is not None and t['R'] < -1.3 and t.get('stop')]
    if over:
        saved = sum((abs(t['pnl']) - t['qty'] * (t['buy'] - t['stop']) for t in over))
        out['habits']['missed_stop'] = {'n': len(over), 'cost': round(sum((t['pnl'] for t in over)), 2), 'saved': round(saved, 2)}
    wins = [t for t in D if t['pnl'] > 0 and t.get('R') is not None]
    losses = [t for t in D if t['pnl'] <= 0]
    if wins and losses:
        (aw, al) = (sum((t['pnl'] for t in wins)) / len(wins), sum((t['pnl'] for t in losses)) / len(losses))
        out['habits']['win_loss'] = {'avg_win': round(aw, 2), 'avg_loss': round(al, 2), 'small_wins': sum((1 for t in wins if t['R'] < 0.5)), 'wins': len(wins)}
    out['playbook'] = _playbook(out)
    if save:
        RULES.write_text(json.dumps(out, indent=1))
    return out

def _texts(key):
    if key in FEATURES:
        (name, what, rule, praise) = FEATURES[key]
        return (name, what, rule, praise)
    (dim, b) = key.split(':', 1)
    if dim == 'time':
        return (f'Buying {b}', f'bought between {b}', f"Avoid new trades {b}: it's your worst time of day.", f'{b} is your best time of day: focus there.')
    return (f'Stocks {b}', f'stock price {b}', f"Avoid stocks {b}: they've cost you the most.", f'Stocks {b} are where you do best.')

def _playbook(r):
    lines = []
    ms = r.get('habits', {}).get('missed_stop')
    if ms and ms['n'] >= 2:
        lines.append(f"Sell at your stop, every time. {ms['n']} trades went past the stop and lost {_m(abs(ms['cost']))}; selling at the stop would have saved about {_m(ms['saved'])}.")
    for m in r['mistakes'][:4]:
        lines.append(f"{m['rule']} ({m['n']} trades like this: {m['win']}% winners, {_m(m['total'])} total; {m['sure']}.)")
    for s in r['strengths'][:2]:
        lines.append(f"Keep doing: {s['praise']} ({s['n']} trades: {s['win']}% winners, {_m(s['total'])}.)")
    wl = r.get('habits', {}).get('win_loss')
    if wl and abs(wl['avg_loss']) > wl['avg_win'] * 1.2:
        lines.append(f"Your average loss ({_m(wl['avg_loss'])}) is bigger than your average win ({_m(wl['avg_win'])}). Cut losers at the stop and sell only half at the first target so winners can run.")
    return lines

def rules():
    try:
        return json.loads(RULES.read_text())
    except Exception:
        return learn()

def features_for_buy(sym, price, when, checks=None, bot=None, qty=None, stop=None, rows=None):
    import mytrades
    f = _check_flags(checks or [], bot)
    trips = [t for t in mytrades.round_trips(rows) if _day(t['opened']) == _day(when) and _ts(t['closed']) <= _ts(when)]
    same = [t for t in trips if t['symbol'] == sym]
    f['rebuy'] = bool(same)
    f['rebuy_higher'] = bool(same) and price > max((t['sell'] for t in same)) * 1.005
    f['after_loss'] = any((t['pnl'] < 0 for t in trips))
    buys_today = [r for r in (rows if rows is not None else mytrades._read()) if r['side'] == 'buy' and _day(r['time']) == _day(when) and (_ts(r['time']) < _ts(when))]
    f['overtrading'] = len(buys_today) >= 3
    allowed = _allowed_risk()
    if allowed and qty and stop and (price > stop):
        f['big_size'] = qty * (price - stop) > 1.5 * allowed
    f['time'] = time_bucket(when)
    f['price'] = price_bucket(price)
    return f

def _matches(f, r=None):
    r = r or rules()
    bad = [m for m in r.get('mistakes', []) if (f.get(m['key']) is True if ':' not in m['key'] else f.get(m['key'].split(':')[0]) == m['key'].split(':', 1)[1])]
    good = [s for s in r.get('strengths', []) if (f.get(s['key']) is True if ':' not in s['key'] else f.get(s['key'].split(':')[0]) == s['key'].split(':', 1)[1])]
    return (bad, good)

def buy_note(f, r=None):
    (bad, good) = _matches(f, r)
    lines = []
    for m in bad[:3]:
        lines.append(f"🧠 ⚠️ {m['name']}: your trades like this are {m['win']}% winners, {_m(m['total'])} over {m['n']} trades. {m['rule']}")
    for s in good[:2]:
        lines.append(f"🧠 ✅ {s['name']}: {s['win']}% winners, {_m(s['total'])} over {s['n']} trades. Good setup for you.")
    cd = cooldown()
    if cd:
        lines.append('🧠 ⛔ ' + cd)
    return lines

def alert_note(ticker, price, when=None):
    when = when or datetime.now(timezone.utc).isoformat()
    f = features_for_buy(ticker, price, when)
    for k in ('chased', 'below_vwap', 'thin_volume', 'downtrend', 'overbought', 'edge_minutes', 'red_market', 'ai_agreed', 'ai_disagreed', 'big_size'):
        f.pop(k, None)
    (bad, good) = _matches(f)
    cd = cooldown()
    if cd:
        return '🧠 ⛔ ' + cd
    if bad:
        return '🧠 ⚠️ For you: ' + '; '.join((f"{m['name'].lower()} ({m['win']}% winners, {_m(m['total'])})" for m in bad[:2]))
    if good:
        return '🧠 ✅ Fits your playbook: ' + '; '.join((s['name'].lower() for s in good[:2]))
    return ''

def cooldown(now=None):
    import mytrades
    r = rules()
    keys = {m['key'] for m in r.get('mistakes', [])}
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(NY).date()
    trips = [t for t in mytrades.round_trips() if _day(t['closed']) == today]
    losses = [t for t in trips if t['pnl'] < 0]
    if 'after_loss' in keys and losses:
        return f"Cool-down: you already lost {_m(abs(sum((t['pnl'] for t in losses))))} today, and your trades after a loss lose more. Done for today is the winning move."
    if 'overtrading' in keys and len({t['buy_id'] for t in trips}) >= 3:
        return 'Cool-down: 3 trades done today. Your 4th+ trades lose money on average.'
    if len(losses) >= 3:
        return 'Cool-down: 3 losing trades today. Stop and review; tomorrow is a new day.'
    return ''

def lesson_today():
    import mytrades
    r = learn()
    today = datetime.now(NY).date()
    trips = [t for t in describe(mytrades.round_trips()) if _day(t['closed']) == today]
    if not trips:
        return None
    pnl = sum((t['pnl'] for t in trips))
    keys = {m['key']: m for m in r.get('mistakes', [])}
    hit = {}
    for t in trips:
        for (k, m) in keys.items():
            v = t['f'].get(k) is True if ':' not in k else t['f'].get(k.split(':')[0]) == k.split(':', 1)[1]
            if v:
                hit.setdefault(k, []).append(t)
    lines = [f"Today: {len(trips)} closed trades, {_m(pnl)} ({sum((t['pnl'] > 0 for t in trips))} of them winners)."]
    for (k, ts) in sorted(hit.items(), key=lambda kv: sum((t['pnl'] for t in kv[1]))):
        lines.append(f"⚠️ {keys[k]['name']} again ({', '.join((t['symbol'] for t in ts))}): {_m(sum((t['pnl'] for t in ts)))} today. {keys[k]['rule']}")
    over = [t for t in trips if t.get('R') is not None and t['R'] < -1.3]
    if over:
        lines.append(f"⚠️ Held past the stop: {', '.join((t['symbol'] for t in over))} ({_m(sum((t['pnl'] for t in over)))}).")
    clean = [t for t in trips if not any((t['f'].get(k) is True if ':' not in k else t['f'].get(k.split(':')[0]) == k.split(':', 1)[1] for k in keys))]
    if clean:
        lines.append(f"✅ Trades that followed your playbook: {_m(sum((t['pnl'] for t in clean)))} over {len(clean)}.")
    if r.get('playbook'):
        lines.append('\nYour playbook (learned from all your trades):')
        lines += [f'{i}. {x}' for (i, x) in enumerate(r['playbook'][:4], 1)]
    return ('📘 Lesson of the day ' + ('✅' if pnl > 0 else '❌'), '\n'.join(lines))

def report_md():
    r = learn()
    out = ['### 🧠 What Trader AI learned from your trades']
    if r.get('note'):
        return '\n'.join(out + [r['note']])
    b = r['base']
    out.append(f"Based on **{r['n']} closed trades** ({b['win']}% winners, {_m(b['total'])} total, {_m(b['avg'])} per trade). Patterns from fewer than 6 trades are early signs, not proof.")
    if r['playbook']:
        out.append('\n**Your playbook**')
        out += [f'{i}. {x}' for (i, x) in enumerate(r['playbook'], 1)]
    if r['mistakes']:
        out += ['\n**What costs you money**', "| Habit | Trades | Win % | Total | Avg per trade | Avg when you didn't |", '|---|---|---|---|---|---|']
        for m in r['mistakes']:
            out.append(f"| {m['name']} | {m['n']} | {m['win']}% | {_m(m['total'])} | {_m(m['avg'])} | {(_m(m['other_avg']) if m['other_avg'] is not None else '-')} |")
    if r['strengths']:
        out += ['\n**What works for you**', '| Setup | Trades | Win % | Total | Avg per trade |', '|---|---|---|---|---|']
        for s in r['strengths']:
            out.append(f"| {s['name']} | {s['n']} | {s['win']}% | {_m(s['total'])} | {_m(s['avg'])} |")
    out.append('\n*Used live: your buy coaching, BUY alerts and an automatic cool-down. Re-learned after every trade. Education only, not advice.*')
    return '\n'.join(out).replace('$', '\\$')

def summary():
    r = rules()
    return {'n': r.get('n', 0), 'playbook': r.get('playbook', [])[:5], 'cooldown': cooldown(), 'mistakes': [{'name': m['name'], 'n': m['n'], 'win': m['win'], 'total': m['total']} for m in r.get('mistakes', [])[:5]], 'strengths': [{'name': s['name'], 'n': s['n'], 'win': s['win'], 'total': s['total']} for s in r.get('strengths', [])[:3]]}
