import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from fastapi import HTTPException


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024).hex()
    return dict(salt=salt, hash=digest, scheme='scrypt-32768-8-1')


def set_password(path, password):
    if len(password) < 12 or len(password) > 256:
        raise ValueError('Use an administrator password of 12–256 characters.')
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(password_hash(password)), 'utf-8')
    temporary.replace(path)


class Auth:
    def __init__(self, settings, store):
        self.settings = settings
        self.store = store
        self.attempts = OrderedDict()
        self.lock = threading.Lock()
        # A missing account still incurs a password hash to avoid cheap login floods.
        self.dummy = password_hash(secrets.token_urlsafe(24))

    def session(self, request, required=True):
        token = request.cookies.get('sentinel_session', '')
        row = None
        if 20 <= len(token) <= 128:
            digest = hashlib.sha256(token.encode()).hexdigest()
            with self.store.connect() as db:
                row = db.execute('SELECT * FROM sessions WHERE token=? AND expires>?', (digest, time.time())).fetchone()
        if required and (row is None or not row['authenticated']):
            raise HTTPException(401, 'Sign in to PC Sentinel.')
        return row

    def issue(self, response, authenticated=False):
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        duration = 43200 if authenticated else 900
        with self.store.lock, self.store.connect() as db:
            db.execute('DELETE FROM sessions WHERE expires<?', (time.time(),))
            # Bound abandoned pre-login sessions even on an unattended LAN service.
            db.execute('DELETE FROM sessions WHERE authenticated=0 AND token IN (SELECT token FROM sessions WHERE authenticated=0 ORDER BY expires DESC LIMIT -1 OFFSET 500)')
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                       (hashlib.sha256(token.encode()).hexdigest(), csrf, time.time() + duration, int(authenticated)))
        response.set_cookie('sentinel_session', token, max_age=duration, httponly=True,
                            secure=self.settings.cookie_secure, samesite='strict', path='/')
        return csrf

    def csrf(self, request, required=True):
        row = self.session(request, required)
        header = request.headers.get('x-csrf-token', '')
        if row is None or not header.isascii() or not hmac.compare_digest(row['csrf'], header):
            raise HTTPException(403, 'Invalid CSRF token. Refresh and try again.')
        origin = request.headers.get('origin')
        if origin:
            try:
                parsed = urlsplit(origin)
            except ValueError:
                raise HTTPException(403, 'Invalid request origin.') from None
            if parsed.netloc.lower() != request.headers.get('host', '').lower() or parsed.scheme != request.url.scheme:
                raise HTTPException(403, 'Cross-origin actions are not allowed.')
        return row

    def login(self, request, response, password):
        self.csrf(request, required=False)
        key = request.client.host if request.client else 'unknown'
        now = time.monotonic()
        # Serialize checks and verification so simultaneous attempts cannot bypass the limiter.
        with self.lock:
            attempts = [t for t in self.attempts.get(key, []) if now - t < 600]
            self.attempts[key] = attempts
            self.attempts.move_to_end(key)
            while len(self.attempts) > 2000:
                self.attempts.popitem(last=False)
            if len(attempts) >= 5:
                raise HTTPException(429, 'Too many attempts. Try again in 10 minutes.')
            stored = json.loads(self.settings.auth_file.read_text('utf-8')) if self.settings.auth_file.exists() else self.dummy
            candidate = password_hash(password, stored['salt'])
            valid = hmac.compare_digest(candidate['hash'], stored['hash']) and self.settings.auth_file.exists()
            if not valid:
                attempts.append(now)
                raise HTTPException(401, 'Incorrect password or administrator not configured.')
            self.attempts.pop(key, None)
        self.revoke(request)
        return self.issue(response, authenticated=True)

    def revoke(self, request):
        token = request.cookies.get('sentinel_session', '')
        with self.store.lock, self.store.connect() as db:
            db.execute('DELETE FROM sessions WHERE token=?', (hashlib.sha256(token.encode()).hexdigest(),))
