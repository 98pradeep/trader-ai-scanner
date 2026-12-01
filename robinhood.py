from __future__ import annotations
import json
import os
import re
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
DATA = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
DATA.mkdir(exist_ok=True)
AUTH = Path(os.getenv('ROBINHOOD_AUTH_FILE') or DATA / 'robinhood_auth.json')
STATUS = DATA / 'robinhood_status.json'
SNAP = Path(os.getenv('ROBINHOOD_SNAP_FILE') or DATA / 'robinhood_snapshot.json')
URL = os.getenv('ROBINHOOD_MCP_URL', 'https://agent.robinhood.com/mcp/trading')
PORT = int(os.getenv('ROBINHOOD_CALLBACK_PORT', '8765'))
REDIRECT = f'http://localhost:{PORT}/callback'
READ_OK = re.compile('^(get|list|search)_', re.I)
NEVER = re.compile('place|review|cancel|submit|create|replace|modify|delete|transfer|deposit|withdraw|buy|sell|update|set_|add_|remove', re.I)
SECRET_KEYS = re.compile('account_?(number|num|id)|^id$|routing|ssn|tax_id', re.I)

class NeedLogin(Exception):
    pass

def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def _read(p, d):
    try:
        return json.loads(p.read_text())
    except Exception:
        return d

def _write_private(p, obj):
    p.write_text(json.dumps(obj))
    try:
        os.chmod(p, 384)
    except Exception:
        pass

def status():
    s = _read(STATUS, {})
    s['has_token'] = bool(_read(AUTH, {}).get('tokens'))
    s['installed'] = installed()
    return s

def _set_status(**kw):
    s = _read(STATUS, {})
    s.update(kw)
    STATUS.write_text(json.dumps(s))

def installed():
    try:
        import mcp
        import mcp.client.auth
        return True
    except Exception:
        return False

def install():
    import subprocess
    import sys
    r = subprocess.run([sys.executable, '-m', 'pip', 'install', 'mcp>=2.3,<3'], capture_output=True, text=True, timeout=600)
    return (r.returncode == 0, (r.stdout + r.stderr)[-800:])

def disconnect():
    for p in (AUTH, SNAP):
        try:
            p.write_text('{}')
        except Exception:
            pass
    _set_status(connected=False, note='Disconnected. Token deleted from this Mac.', auth_url=None)

class _Store:

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken
        d = _read(AUTH, {}).get('tokens')
        return OAuthToken.model_validate(d) if d else None

    async def set_tokens(self, tokens):
        d = _read(AUTH, {})
        d['tokens'] = tokens.model_dump(mode='json', exclude_none=True)
        d['saved'] = _now()
        d['saved_ts'] = time.time()
        _write_private(AUTH, d)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull
        d = _read(AUTH, {}).get('client')
        return OAuthClientInformationFull.model_validate(d) if d else None

    async def set_client_info(self, info):
        d = _read(AUTH, {})
        d['client'] = info.model_dump(mode='json', exclude_none=True)
        _write_private(AUTH, d)

class _Callback:

    def __init__(self):
        (self.result, self.event, self.server) = (None, threading.Event(), None)

    def start(self):
        owner = self

        class H(BaseHTTPRequestHandler):

            def do_GET(self):
                q = parse_qs(urlparse(self.path).query)
                if urlparse(self.path).path != '/callback':
                    self.send_response(404)
                    self.end_headers()
                    return
                owner.result = {k: v[0] for (k, v) in q.items()}
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                ok = 'code' in owner.result
                self.wfile.write(("<html><body style='font-family:-apple-system;padding:40px'><h2>" + ('✅ Robinhood connected to Trader AI (read-only).' if ok else "❌ Robinhood didn't approve the connection.") + '</h2><p>You can close this tab and go back to Trader AI.</p></body></html>').encode())
                owner.event.set()

            def log_message(self, *a):
                pass
        self.server = HTTPServer(('127.0.0.1', PORT), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass

def _provider(interactive, cb=None):
    from mcp.client.auth import OAuthClientProvider
    from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata

    async def redirect(url):
        if not interactive:
            raise NeedLogin('Robinhood needs you to sign in again (press Connect in the app).')
        _set_status(auth_url=url, note='Waiting for you to approve on robinhood.com…')
        try:
            webbrowser.open(url)
        except Exception:
            pass

    async def callback():
        import anyio
        ok = await anyio.to_thread.run_sync(lambda : cb.event.wait(600))
        if not ok or not cb.result or 'code' not in cb.result:
            raise NeedLogin("Sign-in wasn't finished or was declined.")
        return AuthorizationCodeResult(code=cb.result['code'], state=cb.result.get('state'), iss=cb.result.get('iss'))
    meta = OAuthClientMetadata(client_name='Trader AI (read-only coach)', redirect_uris=[REDIRECT], grant_types=['authorization_code', 'refresh_token'], response_types=['code'], token_endpoint_auth_method='none')

    class _Provider(OAuthClientProvider):

        async def _initialize(self):
            await super()._initialize()
            d = _read(AUTH, {})
            try:
                from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
                if d.get('meta'):
                    self.context.oauth_metadata = OAuthMetadata.model_validate(d['meta'])
                if d.get('prm'):
                    self.context.protected_resource_metadata = ProtectedResourceMetadata.model_validate(d['prm'])
                if d.get('as_url'):
                    self.context.auth_server_url = d['as_url']
            except Exception:
                pass
            t = d.get('tokens') or {}
            if t.get('expires_in') and d.get('saved_ts'):
                self.context.token_expiry_time = float(d['saved_ts']) + float(t['expires_in']) - 60
    return _Provider(server_url=URL, client_metadata=meta, storage=_Store(), redirect_handler=redirect, callback_handler=callback)

def _remember_servers(auth):
    try:
        c = auth.context
        d = _read(AUTH, {})
        if c.oauth_metadata:
            d['meta'] = c.oauth_metadata.model_dump(mode='json', exclude_none=True)
        if c.protected_resource_metadata:
            d['prm'] = c.protected_resource_metadata.model_dump(mode='json', exclude_none=True)
        if c.auth_server_url:
            d['as_url'] = c.auth_server_url
        if d.get('tokens'):
            _write_private(AUTH, d)
    except Exception:
        pass

async def _session_run(work, interactive=False, use_auth=True):
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    cb = None
    if interactive:
        cb = _Callback()
        cb.start()
    try:
        auth = _provider(interactive, cb) if use_auth else None
        async with create_mcp_http_client(auth=auth) as hc:
            async with streamable_http_client(URL, http_client=hc) as streams:
                async with ClientSession(streams[0], streams[1]) as s:
                    await s.initialize()
                    if auth is not None:
                        _remember_servers(auth)
                    tl = await s.list_tools()
                    tools = {t.name: t for t in tl.tools}
                    return await work(s, tools)
    finally:
        if cb:
            cb.stop()

def _run(coro_fn, *a, **k):
    import anyio
    return anyio.run(lambda : coro_fn(*a, **k))

def _allowed(name):
    return bool(READ_OK.match(name)) and (not NEVER.search(name.split('_', 1)[1] if '_' in name else name))

async def _call(s, tools, name, args=None):
    if name not in tools:
        return None
    if not _allowed(name):
        raise PermissionError(f'Trader AI is read-only and will not call {name}.')
    res = await s.call_tool(name, args or {})
    if getattr(res, 'is_error', False):
        raise RuntimeError(f'{name}: ' + ' '.join((getattr(c, 'text', '') for c in res.content or []))[:200])
    if getattr(res, 'structured_content', None):
        return res.structured_content
    txt = ' '.join((getattr(c, 'text', '') for c in res.content or [] if getattr(c, 'text', None)))
    try:
        return json.loads(txt)
    except Exception:
        return txt

def _required(tool):
    sch = getattr(tool, 'input_schema', None) or {}
    return (set(sch.get('required', []) or []), set((sch.get('properties') or {}).keys()))

def _flat(r):
    d = dict(r)
    for (k, v) in r.items():
        if isinstance(v, dict):
            for (kk, vv) in v.items():
                d.setdefault(kk, vv)
    return d

def _records(obj, want=('symbol',)):
    out = []

    def walk(o):
        if isinstance(o, dict):
            fo = _flat(o)
            if any((k in fo for k in want)):
                out.append(fo)
            for v in o.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    return out

def _num(x):
    try:
        if isinstance(x, dict):
            x = x.get('amount') or x.get('value')
        return float(str(x).replace('$', '').replace(',', ''))
    except Exception:
        return None

def _first(d, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ''):
            return d[k]
    return None

def _clean(d):
    return {k: v for (k, v) in d.items() if not SECRET_KEYS.search(str(k))}

def norm_position(r, acct_label):
    sym = _first(r, 'symbol', 'ticker', 'instrument_symbol')
    qty = _num(_first(r, 'quantity', 'shares', 'qty'))
    if not sym or not qty:
        return None
    return {'symbol': str(sym).upper(), 'qty': qty, 'avg': _num(_first(r, 'average_buy_price', 'average_cost', 'avg_cost', 'cost_basis_per_share', 'average_price')), 'price': _num(_first(r, 'last_price', 'price', 'current_price', 'mark_price')), 'account': acct_label}

def norm_order(r, acct_label):
    sym = _first(r, 'symbol', 'ticker', 'instrument_symbol')
    side = str(_first(r, 'side', 'action', 'direction') or '').lower()
    state = str(_first(r, 'state', 'status') or '').lower()
    qty = _num(_first(r, 'filled_quantity', 'cumulative_quantity', 'executed_quantity', 'quantity', 'qty'))
    px = _num(_first(r, 'average_price', 'average_fill_price', 'executed_price', 'filled_price', 'price'))
    when = _first(r, 'last_transaction_at', 'executed_at', 'filled_at', 'updated_at', 'created_at', 'time')
    oid = _first(r, 'id', 'order_id')
    if not sym or side not in ('buy', 'sell') or (not qty) or (not px):
        return None
    if state and state not in ('filled', 'partially_filled', 'executed', 'done', 'complete', 'completed'):
        return None
    key = f'rh:{oid}' if oid else f'rh:{sym}:{side}:{qty}:{px}:{when}'
    return {'id': key, 'symbol': str(sym).upper(), 'side': side, 'qty': qty, 'price': px, 'time': str(when or _now()), 'account': acct_label, 'source': 'robinhood'}

async def _fetch(s, tools):
    accts_raw = await _call(s, tools, 'get_accounts') if 'get_accounts' in tools else None
    accounts = []
    for a in _records(accts_raw or {}, want=('account_number', 'account_id', 'type', 'account_type', 'nickname')):
        num = _first(a, 'account_number', 'account_id', 'number', 'id')
        kind = str(_first(a, 'type', 'account_type', 'brokerage_account_type', 'nickname') or 'account')
        agentic = any((isinstance(v, str) and 'agent' in v.lower() for v in a.values()))
        if num:
            accounts.append({'num': str(num), 'label': 'Agentic' if agentic else kind.title()})
    (pos, orders, raw) = ([], [], {})
    pos_tool = next((t for t in ('get_equity_positions', 'get_positions', 'get_portfolio') if t in tools), None)
    ord_tool = next((t for t in ('get_equity_orders', 'get_orders', 'list_orders') if t in tools), None)
    for (tool, sink, norm) in ((pos_tool, pos, norm_position), (ord_tool, orders, norm_order)):
        if not tool:
            continue
        (req, props) = _required(tools[tool])
        acct_key = next((k for k in props if 'account' in k.lower()), None)
        runs = [(a['num'], a['label']) for a in accounts] if acct_key and accounts else [(None, 'All')]
        for (num, label) in runs:
            args = {acct_key: num} if num and acct_key else {}
            if any((r for r in req if r not in args)):
                continue
            try:
                data = await _call(s, tools, tool, args)
            except Exception as e:
                raw.setdefault('errors', []).append(f'{tool}: {type(e).__name__}')
                continue
            for r in _records(data or {}):
                x = norm(r, label)
                if x:
                    sink.append(x)
            raw[f'{tool}:{label}'] = _clean(data) if isinstance(data, dict) else 'list' if isinstance(data, list) else str(data)[:200]
    return {'accounts': [{'label': a['label']} for a in accounts], 'positions': pos, 'orders': orders, 'tools': sorted(tools), 'errors': raw.get('errors', [])}

def connect_async():
    if not installed():
        _set_status(note='Install the connector first (button above).')
        return False

    def job():
        _set_status(note='Opening robinhood.com…', busy=True, started=_now(), error=None)
        try:
            snap = _run(_session_run, _fetch, True)
            _save_snapshot(snap)
            _set_status(connected=True, busy=False, auth_url=None, note='Connected (read-only).', last_sync=_now(), tools=snap.get('tools', []))
        except BaseException as e:
            _set_status(connected=False, busy=False, error=_err(e), note='Connection failed.')
    threading.Thread(target=job, daemon=True).start()
    return True

def _err(e):
    subs = getattr(e, 'exceptions', None)
    if subs:
        return _err(subs[0])
    msg = f'{type(e).__name__}: {str(e)[:200]}'
    try:
        req = getattr(e, 'request', None)
        if req is not None:
            msg += f' [{req.url.host}]'
    except Exception:
        pass
    c = e.__cause__ or e.__context__
    if c is not None and c is not e and (len(msg) < 400):
        msg += ' <- ' + _err(c)
    return msg

def _save_snapshot(snap):
    snap = dict(snap)
    snap['ts'] = _now()
    SNAP.write_text(json.dumps(snap))

def snapshot():
    return _read(SNAP, {})

def fetch_now():
    if not installed() or not _read(AUTH, {}).get('tokens'):
        return None
    (snap, msg) = (None, '')
    for attempt in range(3):
        try:
            snap = _run(_session_run, _fetch, False)
            break
        except BaseException as e:
            msg = _err(e)
            if 'NeedLogin' in msg or '401' in msg or ('Connect' not in msg and 'Timeout' not in msg):
                break
            time.sleep(3 * (attempt + 1))
    if snap is None:
        _set_status(error=msg, connected=not ('NeedLogin' in msg or '401' in msg))
        return None
    _save_snapshot(snap)
    _set_status(connected=True, last_sync=_now(), error=None, tools=snap.get('tools', []))
    return snap

def sync(min_gap_s=180):
    st = _read(STATUS, {})
    if 'Connect' in str(st.get('error') or ''):
        min_gap_s = max(min_gap_s, 900)
    if st.get('last_try') and time.time() - st['last_try'] < min_gap_s:
        return []
    _set_status(last_try=time.time())
    snap = fetch_now()
    if not snap:
        return []
    import mytrades
    msgs = mytrades.ingest(snap.get('orders', []), snap.get('positions', []))
    try:
        mytrades.regrade_missing(8)
    except Exception:
        pass
    return msgs
