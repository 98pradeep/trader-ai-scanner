import json
import urllib.parse
import urllib.request
import streamlit as st
SYMBOL_CHARS = set('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-^=')

@st.cache_data(ttl=3600, show_spinner=False)
def search(query, limit=8):
    url = 'https://query2.finance.yahoo.com/v1/finance/search?' + urllib.parse.urlencode({'q': query, 'quotesCount': limit, 'newsCount': 0})
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
    except Exception:
        return []
    out = []
    for q in data.get('quotes', []):
        if q.get('symbol') and q.get('quoteType') in ('EQUITY', 'ETF', 'CRYPTOCURRENCY'):
            out.append({'symbol': q['symbol'], 'name': q.get('shortname') or q.get('longname') or '', 'exchange': q.get('exchDisp') or q.get('exchange') or ''})
    return out

def ticker_box(label='Stock (symbol or company name)', default='AAPL', key=None):
    raw = st.text_input(label, default, key=key).strip()
    if not raw:
        return default
    up = raw.upper().replace(' ', '')
    if set(up) <= SYMBOL_CHARS and any((c in up for c in '.-^=')):
        return up
    matches = search(raw)
    if any((m['symbol'] == up for m in matches)):
        return up
    if not matches:
        if set(up) <= SYMBOL_CHARS and len(up) <= 5:
            return up
        st.warning(f"Could not find '{raw}'. Try its ticker symbol, for example TSLA for Tesla.")
        return up
    labels = [f"{m['symbol']} - {m['name']} ({m['exchange']})" for m in matches]
    pick = st.selectbox('Did you mean', labels, key=(key or label) + '_pick')
    return matches[labels.index(pick)]['symbol']
