import math
import threading
import time
from dataclasses import replace
import numpy as np
import pandas as pd
import datafix
import engine as E
PERIOD = {'5m': '30d', '15m': '60d', '1h': '1y', '1d': '2y'}
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'}
D = '\\$'
CACHE_SECONDS = 15
(_cache, _cache_lock) = ({}, threading.Lock())

def install_cache():
    if getattr(E.load_prices, '_cached', False):
        return
    original = E.load_prices

    def load_prices(ticker, period, interval, *a, **k):
        (key, now) = ((str(ticker).upper(), period, interval), time.time())
        with _cache_lock:
            hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1].copy()
        df = original(ticker, period, interval, *a, **k)
        if df is not None and len(df):
            with _cache_lock:
                _cache[key] = (now, df)
                if len(_cache) > 250:
                    for (old, _) in sorted(_cache.items(), key=lambda kv: kv[1][0])[:80]:
                        _cache.pop(old, None)
            return df.copy()
        return df
    load_prices._cached = True
    load_prices._datafix = getattr(original, '_datafix', False)
    E.load_prices = load_prices
try:
    install_cache()
except Exception:
    pass

def _n(x, f='{:,.2f}'):
    try:
        return f.format(float(x)) if x is not None and (not (isinstance(x, float) and math.isnan(x))) else 'n/a'
    except Exception:
        return 'n/a'

def candles(ticker, tf):
    return E.drop_partial(E.load_prices(str(ticker).upper().strip(), PERIOD[tf], tf), tf)

def _intraday(tf):
    return E.INTERVAL_MIN.get(tf, 1440) < 1440

def macd(close, fast=12, slow=26, sig=9):
    m = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    s = m.ewm(span=sig, adjust=False).mean()
    return (m, s, m - s)

def momentum(df):
    c = df['close']
    (m, s, h) = macd(c)
    (mid, sd) = (c.rolling(20).mean(), c.rolling(20).std())
    width = (4 * sd / mid).dropna()
    squeeze = len(width) > 60 and width.iloc[-1] <= width.iloc[-120:].quantile(0.15)
    (hist_now, hist_prev) = (float(h.iloc[-1]), float(h.iloc[-2]))
    if hist_now > 0:
        mac = 'MACD is positive and ' + ('growing: upward momentum is building.' if hist_now > hist_prev else 'shrinking: upward momentum is fading.')
    else:
        mac = 'MACD is negative and ' + ('shrinking: the selling is easing.' if hist_now > hist_prev else 'growing: downward momentum is building.')
    (up, lo) = (float(mid.iloc[-1] + 2 * sd.iloc[-1]), float(mid.iloc[-1] - 2 * sd.iloc[-1]))
    last = float(c.iloc[-1])
    band = 'above the upper Bollinger band (stretched, pullbacks are common)' if last > up else 'below the lower Bollinger band (stretched to the downside)' if last < lo else 'inside the Bollinger bands'
    return {'macd_hist': round(hist_now, 4), 'macd_rising': hist_now > hist_prev, 'macd_text': mac, 'squeeze': bool(squeeze), 'band_text': f'Price is {band}.', 'squeeze_text': 'Bollinger squeeze: the price range is unusually tight, which often comes before a big move (either direction).' if squeeze else ''}

def levels(df, k=5, lookback=300):
    d = df.iloc[-lookback:]
    if len(d) < 2 * k + 5:
        return {'price': float(df['close'].iloc[-1]), 'resistance': [], 'support': []}
    (h, l) = (d['high'].to_numpy(float), d['low'].to_numpy(float))
    a = E.atr(d).iloc[-1]
    a = float(a) if not math.isnan(a) else float((d['high'] - d['low']).mean())
    piv = []
    for i in range(k, len(d) - k):
        if h[i] == h[i - k:i + k + 1].max():
            piv.append(h[i])
        if l[i] == l[i - k:i + k + 1].min():
            piv.append(l[i])
    piv.sort()
    clusters = []
    for x in piv:
        if clusters and x - clusters[-1][-1] <= 0.5 * a:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    lv = [(float(np.mean(c)), len(c)) for c in clusters]
    price = float(d['close'].iloc[-1])
    out = {'price': price, 'resistance': [{'price': round(p, 4), 'touches': n} for (p, n) in sorted([x for x in lv if x[0] > price])[:3]], 'support': [{'price': round(p, 4), 'touches': n} for (p, n) in sorted([x for x in lv if x[0] < price], reverse=True)[:3]]}
    days = pd.Index(df.index.date).unique()
    if len(days) >= 2 and len(df) > len(days):
        prev = df[df.index.date == days[-2]]
        today = df[df.index.date == days[-1]]
        out.update(prev_high=float(prev['high'].max()), prev_low=float(prev['low'].min()), prev_close=float(prev['close'].iloc[-1]), today_open=float(today['open'].iloc[0]), gap_pct=round((float(today['open'].iloc[0]) / float(prev['close'].iloc[-1]) - 1) * 100, 2))
    return out

def opening_range(df, tf, minutes=30):
    if not _intraday(tf) or E.INTERVAL_MIN.get(tf, 60) > 15:
        return None
    last_day = df.index[-1].date()
    today = df[df.index.date == last_day]
    first = today[[t.hour * 60 + t.minute < 570 + minutes for t in today.index]]
    first = first[[t.hour * 60 + t.minute >= 570 for t in first.index]]
    if first.empty or len(today) <= len(first):
        return None
    (hi, lo, last) = (float(first['high'].max()), float(first['low'].min()), float(today['close'].iloc[-1]))
    state = 'above' if last > hi else 'below' if last < lo else 'inside'
    return {'high': hi, 'low': lo, 'last': last, 'state': state, 'minutes': minutes, 'text': {'above': f"Price broke ABOVE the first {minutes} minutes' high ({D}{_n(hi)}): buyers won the open.", 'below': f"Price broke BELOW the first {minutes} minutes' low ({D}{_n(lo)}): sellers won the open.", 'inside': f"Price is still inside the first {minutes} minutes' range ({D}{_n(lo)} to {D}{_n(hi)}): no winner yet."}[state]}

def expected_move(ticker):
    d = candles(ticker, '1d')
    if len(d) < 20:
        return None
    a = float(E.atr(d).iloc[-1])
    last = d.iloc[-1]
    today = pd.Timestamp.now(tz=d.index.tz).date() if d.index.tz is not None else pd.Timestamp.now().date()
    used = float(last['high'] - last['low']) / a * 100 if d.index[-1].date() == today and a > 0 else None
    return {'atr_usd': a, 'atr_pct': a / float(last['close']) * 100, 'used_pct': used}

def rel_strength(ticker):
    (t, s) = (candles(ticker, '1d')['close'], candles('SPY', '1d')['close'])
    if len(t) < 25 or len(s) < 25:
        return None
    r = lambda x, n: (float(x.iloc[-1]) / float(x.iloc[-1 - n]) - 1) * 100
    out = {'stock_5d': r(t, 5), 'spy_5d': r(s, 5), 'stock_20d': r(t, 20), 'spy_20d': r(s, 20)}
    out['beating'] = out['stock_20d'] > out['spy_20d'] and out['stock_5d'] > out['spy_5d']
    out['lagging'] = out['stock_20d'] < out['spy_20d'] and out['stock_5d'] < out['spy_5d']
    return out

def multi_timeframe(ticker, p=None):
    p = p or E.Params()
    rows = []
    for tf in ('5m', '15m', '1h', '1d'):
        try:
            df = candles(ticker, tf)
            if len(df) < 60:
                continue
            d = E.analyse(df, tf, p)
            v = E.make_verdict(d, p, None)
            r = d.iloc[-1]
            up = int(r.trend) == 1 and r.ema9 > r.ema20
            down = int(r.trend) == -1 and r.ema9 < r.ema20
            rows.append({'tf': tf, 'action': v['action'], 'bull': int(r.bull_score), 'bear': int(r.bear_score), 'max': int(d.attrs['max_score']), 'trend': 'up' if up else 'down' if down else 'mixed', 'rsi': round(float(r.rsi), 1) if not math.isnan(r.rsi) else None})
        except Exception:
            continue
    (ups, downs) = (sum((r['trend'] == 'up' for r in rows)), sum((r['trend'] == 'down' for r in rows)))
    if rows and ups == len(rows):
        verdict = 'All timeframes point UP: the strongest kind of agreement.'
    elif rows and downs == len(rows):
        verdict = 'All timeframes point DOWN: stay away from buying.'
    elif ups > downs:
        verdict = f'Mostly up ({ups} of {len(rows)}). Better when the bigger timeframes (1h, daily) are the ones pointing up.'
    elif downs > ups:
        verdict = f'Mostly down ({downs} of {len(rows)}). Short-term bounces against a falling bigger trend often fail.'
    else:
        verdict = 'The timeframes disagree. Mixed signals usually mean waiting.'
    return {'ticker': str(ticker).upper(), 'rows': rows, 'up': ups, 'down': downs, 'verdict': verdict}

def deep_dive(ticker, tf='15m', p=None):
    p = p or E.Params()
    ticker = str(ticker).upper().strip()
    df = candles(ticker, tf)
    if len(df) < 60:
        return {'error': f'Only {len(df)} candles for {ticker} on {tf}. Check the symbol or try the daily chart.'}
    d = E.analyse(df, tf, p)
    v = E.make_verdict(d, p, None)
    (r, plan) = (d.iloc[-1], v['plan'])
    (lv, mo, orng) = (levels(df), momentum(df), opening_range(df, tf))
    mtf = multi_timeframe(ticker, p)
    em = _safe(expected_move, ticker)
    rs = _safe(rel_strength, ticker)
    zones = [{'side': side, 'kind': z[3], 'bottom': float(z[0]), 'top': float(z[1])} for (side, key) in (('support', 'bull_zones'), ('resistance', 'bear_zones')) for z in d.attrs.get(key, [])]
    (good, bad, pts) = ([], [], 0)
    if v['action'] == 'BUY':
        pts += 3
        good.append("The app's entry rules all line up (BUY).")
    elif v['action'] == 'AVOID':
        pts -= 3
        bad.append('Sellers are in control on this chart (AVOID).')
    else:
        need = d.attrs['need_score']
        if r.bull_score >= need - 1:
            pts += 1
            good.append(f"Close to a setup: bull score {int(r.bull_score)}/{d.attrs['max_score']}, waiting for a trigger.")
        else:
            bad.append(f"Weak setup: bull score only {int(r.bull_score)}/{d.attrs['max_score']}.")
    higher = [x for x in mtf['rows'] if E.INTERVAL_MIN[x['tf']] > E.INTERVAL_MIN[tf]]
    hup = sum((x['trend'] == 'up' for x in higher))
    hdown = sum((x['trend'] == 'down' for x in higher))
    pts += hup - hdown
    if higher:
        (good if hup > hdown else bad if hdown > hup else bad).append(f'Bigger timeframes: {hup} up, {hdown} down out of {len(higher)}.')
    if rs:
        if rs['beating']:
            pts += 1
            good.append(f"Beating the market: {rs['stock_20d']:+.1f}% vs SPY {rs['spy_20d']:+.1f}% over 20 days.")
        elif rs['lagging']:
            pts -= 1
            bad.append(f"Lagging the market: {rs['stock_20d']:+.1f}% vs SPY {rs['spy_20d']:+.1f}% over 20 days.")
    if plan and lv['resistance']:
        first = lv['resistance'][0]['price']
        if first < plan['target']:
            pts -= 1
            bad.append(f"A resistance level at {D}{_n(first)} sits before the target {D}{_n(plan['target'])}: price may stall there.")
        else:
            pts += 1
            good.append(f'Clear room up to the target: the nearest resistance is {D}{_n(first)}.')
    if orng:
        if orng['state'] == 'above':
            pts += 1
            good.append(orng['text'])
        elif orng['state'] == 'below':
            pts -= 1
            bad.append(orng['text'])
    if mo['macd_hist'] > 0 and mo['macd_rising']:
        pts += 1
        good.append(mo['macd_text'])
    elif mo['macd_hist'] < 0 and (not mo['macd_rising']):
        pts -= 1
        bad.append(mo['macd_text'])
    if not math.isnan(r.rsi) and r.rsi > 75:
        pts -= 1
        bad.append(f'RSI {r.rsi:.0f}: overbought, buying here means chasing.')
    if em and em['used_pct'] is not None and (em['used_pct'] > 90):
        pts -= 1
        bad.append(f"Today's move already used {em['used_pct']:.0f}% of a normal day's range: late to the party.")
    if plan and plan['stop_pct'] < 1 and _intraday(tf):
        bad.append(f"Stop is only {plan['stop_pct']:.2f}% away: normal wiggles can knock it out.")
    grade = 'A' if pts >= 6 else 'B' if pts >= 4 else 'C' if pts >= 2 else 'D' if pts >= 0 else 'F'
    return {'ticker': ticker, 'tf': tf, 'action': v['action'], 'headline': v['headline'], 'price': float(r.close), 'grade': grade, 'points': pts, 'good': good, 'bad': bad, 'plan': plan if v['action'] == 'BUY' else None, 'levels': lv, 'zones': zones, 'momentum': mo, 'opening_range': orng, 'mtf': mtf, 'expected_move': em, 'rel_strength': rs, 'pattern': r.pattern or None, 'time': str(v['time'])}

def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None
SCREENS = {'gainers': 'day_gainers', 'losers': 'day_losers', 'active': 'most_actives', 'small': 'small_cap_gainers'}

def top_movers(kind='gainers', count=12, max_price=None):
    import requests
    (quotes, err) = (None, None)
    for host in ('query1', 'query2'):
        try:
            r = requests.get(f'https://{host}.finance.yahoo.com/v1/finance/screener/predefined/saved', headers=UA, timeout=10, params={'scrIds': SCREENS.get(kind, 'day_gainers'), 'count': 50})
            r.raise_for_status()
            quotes = r.json()['finance']['result'][0]['quotes']
            break
        except Exception as e:
            err = e
    if quotes is None:
        return {'error': f"Yahoo's movers list is not reachable right now ({type(err).__name__}). Try again in a minute."}
    rows = []
    for q in quotes:
        px = q.get('regularMarketPrice')
        if not q.get('symbol') or px is None:
            continue
        avg = q.get('averageDailyVolume3Month') or 0
        rows.append({'symbol': q['symbol'], 'name': (q.get('shortName') or '')[:28], 'price': float(px), 'change_pct': round(float(q.get('regularMarketChangePercent') or 0), 2), 'rel_volume': round((q.get('regularMarketVolume') or 0) / avg, 1) if avg else None, 'affordable': max_price is None or float(px) <= max_price})
    rows.sort(key=lambda x: (not x['affordable'],))
    return {'kind': kind, 'rows': rows[:count], 'max_price': max_price}

def position_size(account, risk_pct, entry, stop, target=None, max_pos_pct=100.0, fractional=True):
    (entry, stop) = (float(entry), float(stop))
    if not (entry > 0 and 0 < stop < entry):
        return {'error': 'The stop has to be below the entry price (this calculator is for buying).'}
    risk_cash = float(account) * float(risk_pct) / 100
    per = entry - stop
    qty = min(risk_cash / per, float(account) * float(max_pos_pct) / 100 / entry)
    qty = math.floor(qty * 10000) / 10000 if fractional else math.floor(qty)
    out = {'shares': qty, 'cost': qty * entry, 'max_loss': qty * per, 'risk_budget': risk_cash, 'stop_pct': per / entry * 100}
    if target:
        out.update(target=float(target), gain=qty * (float(target) - entry), rr=(float(target) - entry) / per)
    return out

def fmt_deep(r):
    if 'error' in r:
        return f"⚠️ {r['error']}"
    icon = {'A': '🟢', 'B': '🟢', 'C': '🟡', 'D': '🟠', 'F': '🔴'}[r['grade']]
    out = [f"### 🔬 Deep dive: {r['ticker']} ({r['tf']}) · setup grade {icon} **{r['grade']}**", f"Signal **{r['action']}** · last price **{D}{_n(r['price'])}** · {r['headline']}", '']
    if r['good']:
        out += ['**In its favour**'] + [f'- ✅ {x}' for x in r['good']]
    if r['bad']:
        out += ['', '**Against it**'] + [f'- ⚠️ {x}' for x in r['bad']]
    lv = r['levels']
    out += ['', '**Key prices**']
    if lv['resistance']:
        out.append('- Resistance (ceilings): ' + ', '.join((f"{D}{_n(x['price'])}" + (f" ({x['touches']} touches)" if x['touches'] > 1 else '') for x in lv['resistance'])))
    if lv['support']:
        out.append('- Support (floors): ' + ', '.join((f"{D}{_n(x['price'])}" + (f" ({x['touches']} touches)" if x['touches'] > 1 else '') for x in lv['support'])))
    if 'prev_high' in lv:
        out.append(f"- Yesterday: high {D}{_n(lv['prev_high'])}, low {D}{_n(lv['prev_low'])}, close {D}{_n(lv['prev_close'])}; today opened {D}{_n(lv['today_open'])} ({lv['gap_pct']:+.2f}% gap)")
    if r['zones']:
        out.append('- Zones on the chart: ' + '; '.join((f"{z['kind']} {z['side']} {D}{_n(z['bottom'])}-{D}{_n(z['top'])}" for z in r['zones'])))
    mo = r['momentum']
    out += ['', '**Momentum**', f"- {mo['macd_text']}", f"- {mo['band_text']}"] + ([f"- {mo['squeeze_text']}"] if mo['squeeze'] else [])
    if r['pattern']:
        out.append(f"- Last candle: {r['pattern']}")
    em = r['expected_move']
    if em:
        out.append(f"- A normal day moves about {D}{_n(em['atr_usd'])} ({em['atr_pct']:.1f}%)" + (f"; today has used {em['used_pct']:.0f}% of that." if em['used_pct'] is not None else '.'))
    out += ['', fmt_mtf(r['mtf'], title=False)]
    if r['plan']:
        p = r['plan']
        out.append(f"\n**Plan:** entry about {D}{_n(p['entry'])}, stop {D}{_n(p['stop'])}, target {D}{_n(p['target'])}.")
    out.append('\n*The grade rates how clean the setup looks right now. It is not a prediction. Practise on paper first.*')
    return '\n'.join(out)

def fmt_mtf(m, title=True):
    if not m['rows']:
        return '⚠️ No timeframe had enough data.'
    icon = {'BUY': '🟢', 'WAIT': '⚪', 'AVOID': '🔴'}
    arrow = {'up': '⬆️ up', 'down': '⬇️ down', 'mixed': '↔️ mixed'}
    out = ([f"### ⏱️ {m['ticker']} on every timeframe"] if title else ['**Timeframes**']) + ['', '| Timeframe | Signal | Trend | Bull score | RSI |', '|---|---|---|---|---|']
    out += [f"| {x['tf']} | {icon.get(x['action'], '')} {x['action']} | {arrow[x['trend']]} | {x['bull']}/{x['max']} | {x['rsi']} |" for x in m['rows']]
    out.append(f"\n{m['verdict']}")
    return '\n'.join(out)

def fmt_levels(ticker, tf, lv, orng):
    out = [f'### 📏 Key prices for {ticker} ({tf})', f"Last price **{D}{_n(lv['price'])}**"]
    out += [f"- 🔺 Resistance {D}{_n(x['price'])}" + (f" · {x['touches']} touches" if x['touches'] > 1 else '') for x in lv['resistance']] or ['- No resistance found above the price in the loaded candles (new highs).']
    out += [f"- 🔻 Support {D}{_n(x['price'])}" + (f" · {x['touches']} touches" if x['touches'] > 1 else '') for x in lv['support']] or ['- No support found below the price in the loaded candles.']
    if 'prev_high' in lv:
        out.append(f"- Yesterday's high {D}{_n(lv['prev_high'])}, low {D}{_n(lv['prev_low'])}, close {D}{_n(lv['prev_close'])}. Today opened {D}{_n(lv['today_open'])} ({lv['gap_pct']:+.2f}%).")
    if orng:
        out.append(f"- {orng['text']}")
    out.append('\n*Support is a floor where buyers stepped in before; resistance is a ceiling where sellers did. More touches = a level more traders are watching.*')
    return '\n'.join(out)

def fmt_movers(r):
    if 'error' in r:
        return f"⚠️ {r['error']}"
    names = {'gainers': '🚀 Top gainers today', 'losers': '📉 Top losers today', 'active': '🔥 Most active today', 'small': '🚀 Small-cap gainers today'}
    out = [f"### {names.get(r['kind'], 'Movers')}", '', '| Stock | Price | Change | Volume vs normal | Fits your money |', '|---|---|---|---|---|']
    out += [f"| {x['symbol']} {x['name']} | {D}{_n(x['price'])} | {x['change_pct']:+.1f}% | {(str(x['rel_volume']) + 'x' if x['rel_volume'] else 'n/a')} | {('✅' if x['affordable'] else '❌')} |" for x in r['rows']]
    out.append('\nBig movers are where day traders look, but chasing a stock that is already up a lot is risky. Ask me to *deep dive* one before doing anything.')
    return '\n'.join(out)

def fmt_size(r, entry, stop):
    if 'error' in r:
        return f"⚠️ {r['error']}"
    out = [f'### 🧮 Position size', f"Entry {D}{_n(entry)}, stop {D}{_n(stop)} ({r['stop_pct']:.2f}% away). Your rule lets you risk {D}{_n(r['risk_budget'])}.", f"- Buy **{r['shares']:g} shares** for about {D}{_n(r['cost'])}", f"- If the stop is hit you lose about **{D}{_n(r['max_loss'])}**"]
    if 'gain' in r:
        out.append(f"- At the target {D}{_n(r['target'])} you make about **{D}{_n(r['gain'])}** (reward/risk {r['rr']:.1f} : 1)")
    return '\n'.join(out)
