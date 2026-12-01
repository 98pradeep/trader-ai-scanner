import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secretbox
DATA = Path(os.getenv('TRADER_DATA_DIR', 'trader_data'))
DATA.mkdir(exist_ok=True)
NTFY = 'https://ntfy.sh'
MODE = DATA / 'robinhood_mode.json'
KEYFILE = DATA / 'robinhood_cloudkey.txt'
ENC = DATA / 'robinhood_auth.enc'
CSTATE = DATA / 'rhcloud.json'

def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def _read(p, d):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return d

def _write(p, obj, private=False):
    Path(p).write_text(json.dumps(obj))
    if private:
        try:
            os.chmod(p, 384)
        except Exception:
            pass

def _topic():
    t = os.getenv('NTFY_TOPIC')
    if not t:
        t = _read(DATA / 'notify.json', {}).get('phone_topic')
    return f'{t}-rh' if t else None

def in_cloud():
    return bool(os.getenv('NTFY_TOPIC'))

def _post(kind, key, obj):
    import requests
    t = _topic()
    if not t:
        return False
    body = secretbox.seal(key, dict(obj, kind=kind, ts=obj.get('ts') or time.time()))
    r = requests.post(f'{NTFY}/{t}', data=body.encode(), headers={'Title': kind, 'Filename': f'{kind}.txt'}, timeout=30)
    r.raise_for_status()
    return True

def _poll(key, since='12h'):
    import requests
    t = _topic()
    if not t:
        return []
    r = requests.get(f'{NTFY}/{t}/json', params={'poll': '1', 'since': since}, timeout=20)
    r.raise_for_status()
    out = []
    for line in r.text.splitlines():
        try:
            m = json.loads(line)
            if m.get('event') != 'message':
                continue
            txt = m.get('message') or ''
            if m.get('attachment', {}).get('url') and (not txt.startswith('SB1.')):
                a = requests.get(m['attachment']['url'], timeout=30)
                if a.status_code != 200:
                    continue
                txt = a.text
            d = secretbox.unseal(key, txt)
            if isinstance(d, dict) and d.get('kind') == m.get('title', d.get('kind')):
                out.append(d)
        except Exception:
            continue
    return sorted(out, key=lambda d: d.get('ts', 0))

def mode():
    return _read(MODE, {'mode': 'mac'})

def mac_key():
    try:
        k = KEYFILE.read_text().strip()
        secretbox._raw(k)
        return k
    except Exception:
        return None

def start_handoff():
    import robinhood
    if not robinhood.status().get('has_token'):
        raise RuntimeError('Connect Robinhood on this Mac first (the Connect button), then move it to the cloud.')
    k = mac_key()
    if not k:
        k = secretbox.new_key()
        KEYFILE.write_text(k)
        try:
            os.chmod(KEYFILE, 384)
        except Exception:
            pass
    m = mode()
    m.update(mode='handoff', started=_now(), handoff_ts=0, note='Waiting for the cloud to pick it up…')
    _write(MODE, m)
    publish_handoff(force=True)
    return k

def publish_handoff(force=False):
    import robinhood
    import mytrades
    m = mode()
    if m.get('mode') != 'handoff' or (not force and time.time() - m.get('handoff_ts', 0) < 3600):
        return False
    k = mac_key()
    auth = robinhood._read(robinhood.AUTH, {})
    if not k or not auth.get('tokens'):
        return False
    ts = time.time()
    rows = mytrades._read()[-400:]
    _post('handoff', k, {'ts': ts, 'auth': auth, 'rows': rows, 'holdings': mytrades.holdings()})
    m.update(handoff_ts=ts, handoff_at=_now())
    _write(MODE, m)
    return True

def mac_tick(min_gap_s=300):
    m = mode()
    if m.get('mode') not in ('handoff', 'cloud'):
        return False
    if time.time() - m.get('polled', 0) < min_gap_s:
        return m['mode'] == 'cloud'
    m['polled'] = time.time()
    _write(MODE, m)
    k = mac_key()
    if not k:
        return False
    try:
        msgs = _poll(k)
    except Exception as e:
        m['note'] = f"Couldn't reach the phone channel: {type(e).__name__}"
        _write(MODE, m)
        return m['mode'] == 'cloud'
    ok = [d for d in msgs if d['kind'] == 'cloud-ok' and d.get('adopted', 0) >= m.get('handoff_ts', 0) - 1]
    if m['mode'] == 'handoff' and ok:
        m.update(mode='cloud', cloud_since=_now(), note='The cloud is reading Robinhood now.')
        _write(MODE, m)
        import robinhood
        robinhood._set_status(note='Read by the cloud scanner (this Mac no longer talks to Robinhood).', error=None)
    elif m['mode'] == 'handoff':
        publish_handoff()
    snaps = [d for d in msgs if d['kind'] == 'snap']
    if m.get('mode') == 'cloud' and snaps:
        _merge_snap(snaps[-1])
    return mode().get('mode') == 'cloud'

def _merge_snap(s):
    import mytrades
    import robinhood
    m = mode()
    if s['ts'] <= m.get('snap_ts', 0):
        return
    rows = mytrades._read()
    have = {r['id']: i for (i, r) in enumerate(rows)}
    for r in s.get('rows', []):
        if r['id'] in have:
            rows[have[r['id']]] = r
        else:
            rows.append(r)
    mytrades._save(rows)
    if s.get('holdings'):
        (DATA / 'my_holdings.json').write_text(json.dumps(s['holdings']))
    st = s.get('status') or {}
    robinhood._set_status(connected=bool(st.get('connected', True)), last_sync=st.get('last_sync'), error='cloud: ' + st['error'] if st.get('error') else None, note='Read by the cloud scanner (this Mac no longer talks to Robinhood).')
    m.update(snap_ts=s['ts'], snap_at=_now())
    _write(MODE, m)

def bring_back():
    k = mac_key()
    if k:
        try:
            _post('stop', k, {'ts': time.time()})
        except Exception:
            pass
    _write(MODE, {'mode': 'mac', 'note': 'Robinhood reading is back on this Mac. Press Connect to sign in again.'})
    import robinhood
    robinhood.disconnect()

def cloud_key():
    k = os.getenv('RH_KEY', '').strip()
    try:
        secretbox._raw(k)
        return k
    except Exception:
        return None

def _auth_file():
    import robinhood
    return robinhood.AUTH

def cloud_tick(notify=True, min_gap_s=300):
    k = cloud_key()
    if not k:
        return []
    import robinhood
    import mytrades
    cs = _read(CSTATE, {})
    af = _auth_file()
    if not robinhood._read(af, {}).get('tokens') and ENC.exists():
        try:
            _write(af, secretbox.unseal(k, ENC.read_text()), private=True)
        except Exception as e:
            cs['note'] = f'cached pass unreadable ({e}); waiting for a new hand-off'
    if time.time() - cs.get('polled', 0) >= (600 if robinhood._read(af, {}).get('tokens') else 120):
        cs['polled'] = time.time()
        try:
            msgs = _poll(k)
        except Exception:
            msgs = []
        for d in msgs:
            if d['kind'] == 'stop' and d['ts'] > cs.get('adopted', 0):
                _write(af, {}, private=True)
                ENC.write_text('')
                cs.update(adopted=d['ts'], stopped=_now())
            elif d['kind'] in ('handoff', 'auth-backup') and d['ts'] > cs.get('adopted', 0) and d.get('auth', {}).get('tokens'):
                if d['kind'] == 'auth-backup' and robinhood._read(af, {}).get('tokens'):
                    continue
                _write(af, d['auth'], private=True)
                cs['adopted'] = d['ts']
                if d['kind'] == 'handoff':
                    _adopt_rows(d.get('rows', []), d.get('holdings'))
                    try:
                        _post('cloud-ok', k, {'adopted': d['ts']})
                    except Exception:
                        pass
        _write(CSTATE, cs)
    if not robinhood._read(af, {}).get('tokens'):
        return []
    before = af.read_text() if af.exists() else ''
    msgs = robinhood.sync(min_gap_s=min_gap_s)
    after = af.read_text() if af.exists() else ''
    if after and (after != before or not ENC.exists() or (not ENC.read_text())):
        ENC.write_text(secretbox.seal(k, json.loads(after)))
        if after != before and json.loads(after).get('tokens') != json.loads(before or '{}').get('tokens'):
            try:
                _post('auth-backup', k, {'ts': time.time(), 'auth': json.loads(after)})
            except Exception:
                pass
    _publish_snap(k, cs, force=bool(msgs))
    return msgs

def _adopt_rows(rows, holdings):
    import mytrades
    mine = mytrades._read()
    have = {r['id'] for r in mine}
    mine += [r for r in rows if r['id'] not in have]
    mine.sort(key=lambda r: mytrades._ts(r['time']))
    mytrades._save(mine)
    if holdings:
        (DATA / 'my_holdings.json').write_text(json.dumps(holdings))

def _publish_snap(k, cs, force=False):
    import robinhood
    import mytrades
    st = robinhood._read(robinhood.STATUS, {})
    cut = datetime.now(timezone.utc) - timedelta(days=10)
    rows = [r for r in mytrades._read() if mytrades._ts(r['time']) >= cut]
    sig = json.dumps([len(rows), rows[-1]['id'] if rows else '', [r.get('grade') for r in rows], mytrades.holdings().get('rows'), st.get('error')], default=str)
    if not force and sig == cs.get('snap_sig') and (time.time() - cs.get('snap_t', 0) < 1800):
        return
    try:
        _post('snap', k, {'ts': time.time(), 'rows': rows, 'holdings': mytrades.holdings(), 'status': {'connected': st.get('connected'), 'last_sync': st.get('last_sync'), 'error': st.get('error')}})
        cs.update(snap_sig=sig, snap_t=time.time())
        _write(CSTATE, cs)
    except Exception:
        pass

def cloud_status():
    cs = _read(CSTATE, {})
    return {'key_set': bool(cloud_key()), 'has_pass': bool(ENC.exists() and ENC.read_text().strip()), **cs}
