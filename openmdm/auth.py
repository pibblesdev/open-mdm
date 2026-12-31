"""Sign-in with a password or Google, and server-side sessions."""
import hashlib
import hmac
import secrets

SESSION_HOURS = 12


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26).hex()


def set_password(pg, username, password):
    salt = secrets.token_bytes(16)
    with pg.transaction():
        pg.execute("INSERT INTO app_user (username, password_hash) VALUES (%s, %s) ON CONFLICT (username) DO UPDATE "
                   "SET password_hash = excluded.password_hash", (username, f"{salt.hex()}${_hash(password, salt)}"))
        pg.execute("DELETE FROM app_session WHERE username = %s", (username,))


def sign_in(pg, username, password):
    row = pg.execute("SELECT password_hash FROM app_user WHERE username = %s", (username,)).fetchone()
    # Hash even for unknown users, so response time doesn't reveal who exists.
    salt, expected = (row and row[0] or "00$").split("$")
    if not hmac.compare_digest(_hash(password, bytes.fromhex(salt)), expected):
        return None
    return _start_session(pg, username)


def _start_session(pg, username):
    token = secrets.token_urlsafe(32)
    pg.execute("DELETE FROM app_session WHERE expires_at < now()")
    pg.execute("INSERT INTO app_session VALUES (%s, %s, now() + make_interval(hours => %s))",
               (_digest(token), username, SESSION_HOURS))
    return token


def user_for(pg, token):
    row = pg.execute("SELECT username FROM app_session WHERE token_hash = %s AND expires_at > now()",
                     (_digest(token),)).fetchone()
    return row and row[0]


def sign_out(pg, token):
    pg.execute("DELETE FROM app_session WHERE token_hash = %s", (_digest(token),))


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()
