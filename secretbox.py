import base64
import hashlib
import hmac
import json
import os
import zlib

class BadKey(Exception):
    pass

def new_key():
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('=')

def _raw(key):
    k = (key or '').strip()
    try:
        b = base64.urlsafe_b64decode(k + '=' * (-len(k) % 4))
    except Exception:
        raise BadKey("RH_KEY isn't a valid key")
    if len(b) != 32:
        raise BadKey('RH_KEY has the wrong length')
    return b

def _subkeys(key):
    b = _raw(key)
    return (hmac.new(b, b'enc', hashlib.sha256).digest(), hmac.new(b, b'mac', hashlib.sha256).digest())

def _stream(k, nonce, n):
    (out, i) = (bytearray(), 0)
    while len(out) < n:
        out += hmac.new(k, nonce + i.to_bytes(8, 'big'), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])

def seal(key, obj):
    (ek, mk) = _subkeys(key)
    pt = zlib.compress(json.dumps(obj, separators=(',', ':')).encode(), 9)
    nonce = os.urandom(16)
    ct = bytes((a ^ b for (a, b) in zip(pt, _stream(ek, nonce, len(pt)))))
    tag = hmac.new(mk, nonce + ct, hashlib.sha256).digest()
    return 'SB1.' + base64.urlsafe_b64encode(nonce + ct + tag).decode().rstrip('=')

def unseal(key, text):
    (ek, mk) = _subkeys(key)
    t = (text or '').strip()
    if not t.startswith('SB1.'):
        raise BadKey('not a sealed message')
    t = t[4:]
    try:
        b = base64.urlsafe_b64decode(t + '=' * (-len(t) % 4))
    except Exception:
        raise BadKey('damaged message')
    if len(b) < 48:
        raise BadKey('damaged message')
    (nonce, ct, tag) = (b[:16], b[16:-32], b[-32:])
    if not hmac.compare_digest(tag, hmac.new(mk, nonce + ct, hashlib.sha256).digest()):
        raise BadKey('wrong key or tampered message')
    pt = bytes((a ^ b for (a, b) in zip(ct, _stream(ek, nonce, len(ct)))))
    return json.loads(zlib.decompress(pt))
