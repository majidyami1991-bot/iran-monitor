"""Authentication module for Iran Monitor.
Manages user credentials with salted PBKDF2-SHA256 hashing in PostgreSQL.
"""
import os
import re
import json
import hmac
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

DSN = os.environ.get('DATABASE_URL', '')

# PBKDF2 parameters (OWASP recommended standard)
HASH_ALGORITHM = 'sha256'
ITERATIONS = 100_000
SESSION_TTL_HOURS = 24
USERNAME_RE = re.compile(r'^[a-z0-9._-]{3,32}$')

router = APIRouter(prefix='/api/v1/auth', tags=['authentication'])

# Legacy seeded analyst usernames to purge once on migration (admins create users manually via User Management)
LEGACY_SEEDED_USERNAMES = (
    'r.karimi',
    'm.alavi',
    's.hashemi',
    'a.moradi',
    'f.tehrani',
    'n.ebrahimi',
    'k.rostami',
    'z.ahmadi',
    'h.soleimani',
    'd.rezvani',
)

def generate_salt() -> str:
    """Generate a cryptographically secure random 16-byte hex salt."""
    return secrets.token_hex(16)

def hash_password(password: str, salt: str) -> str:
    """Hash password using PBKDF2-HMAC-SHA256 with 100k rounds."""
    dk = hashlib.pbkdf2_hmac(
        HASH_ALGORITHM,
        password.encode('utf-8'),
        salt.encode('utf-8'),
        ITERATIONS
    )
    return dk.hex()

def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """Verify password in constant time to prevent timing attacks."""
    computed_hash = hash_password(password, salt)
    return hmac.compare_digest(computed_hash, expected_hash)

def hash_token(token: str) -> str:
    """Hash a session token with SHA-256 before storing or querying in DB."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()

def extract_token(request: Request) -> str | None:
    """Extract bearer or custom x-im-token from request headers."""
    auth_header = request.headers.get('authorization', '')
    if auth_header.lower().startswith('bearer '):
        token = auth_header[7:].strip()
        if token:
            return token
    custom = request.headers.get('x-im-token', '').strip()
    return custom or None

def get_client_ip(request: Request) -> str:
    """Best-effort client IP extraction."""
    forwarded = request.headers.get('x-forwarded-for', '').split(',')[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else 'unknown'

def log_user_activity(
    username: str,
    event_type: str,
    granularity: str = 'auth',
    user_id: int | None = None,
    method: str | None = None,
    path: str | None = None,
    status_code: int | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    detail: dict | None = None,
    conn=None,
):
    """Persist a user activity event without interrupting the caller on error."""
    try:
        detail_json = json.dumps(detail) if detail is not None else None
        sql = '''
            INSERT INTO user_activity_logs
                (user_id, username, event_type, granularity, method, path, status_code, ip_address, user_agent, detail)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        '''
        params = (user_id, username, event_type, granularity, method, path, status_code, ip_address, user_agent, detail_json)
        if conn is not None:
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            with psycopg.connect(DSN) as c:
                with c.cursor() as cur:
                    cur.execute(sql, params)
                c.commit()
    except Exception as e:
        print(f"[Auth] Warning: Failed to log user activity: {e}")

def get_user_from_token(token: str | None) -> dict | None:
    """Look up an active, non-expired user session by raw token."""
    if not token:
        return None
    token_h = hash_token(token)
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('''
                SELECT u.id, u.username, u.name, u.role, u.department, u.clearance_level, u.avatar, u.badge_color
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = %s
                  AND s.revoked_at IS NULL
                  AND s.expires_at > now()
                  AND u.status = 'active'
            ''', (token_h,))
            row = cur.fetchone()
            if not row:
                return None
            return {
                'id': row[0],
                'username': row[1],
                'name': row[2],
                'role': row[3],
                'department': row[4],
                'clearance_level': row[5],
                'avatar': row[6],
                'badge_color': row[7],
            }

def require_admin(request: Request) -> dict:
    """Ensure the caller is authenticated as the admin user."""
    user = get_user_from_token(extract_token(request))
    if not user:
        raise HTTPException(status_code=401, detail='نشست کاربری معتبر نیست. لطفاً دوباره وارد شوید.')
    if user['username'] != 'admin':
        raise HTTPException(status_code=403, detail='دسترسی فقط برای مدیر ارشد (admin) مجاز است.')
    return user

def init_users_table(conn_or_dsn=None):
    """Ensure users, sessions, and activity log tables exist and seed initial users."""
    target_dsn = conn_or_dsn if isinstance(conn_or_dsn, str) else DSN
    with psycopg.connect(target_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    id serial PRIMARY KEY,
                    username text UNIQUE NOT NULL,
                    password_hash text NOT NULL,
                    salt text NOT NULL,
                    name text NOT NULL,
                    role text NOT NULL,
                    department text NOT NULL,
                    clearance_level text NOT NULL,
                    avatar text,
                    badge_color text DEFAULT 'emerald',
                    status text NOT NULL DEFAULT 'active',
                    suspended_at timestamptz,
                    suspended_by text,
                    deleted_at timestamptz,
                    deleted_by text,
                    created_at timestamptz DEFAULT now(),
                    last_login timestamptz
                );
                ALTER TABLE users ADD COLUMN IF NOT EXISTS status text NOT NULL DEFAULT 'active';
                ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at timestamptz;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_by text;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_at timestamptz;
                ALTER TABLE users ADD COLUMN IF NOT EXISTS deleted_by text;
                CREATE INDEX IF NOT EXISTS users_username_idx ON users(username);
                CREATE INDEX IF NOT EXISTS users_status_idx ON users(status);

                CREATE TABLE IF NOT EXISTS user_sessions (
                    token_hash text PRIMARY KEY,
                    user_id integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    username text NOT NULL,
                    created_at timestamptz DEFAULT now(),
                    expires_at timestamptz NOT NULL,
                    revoked_at timestamptz
                );
                CREATE INDEX IF NOT EXISTS user_sessions_user_idx ON user_sessions(user_id);

                CREATE TABLE IF NOT EXISTS user_activity_logs (
                    id bigserial PRIMARY KEY,
                    user_id integer REFERENCES users(id) ON DELETE SET NULL,
                    username text NOT NULL,
                    event_type text NOT NULL,
                    granularity text NOT NULL DEFAULT 'auth',
                    method text,
                    path text,
                    status_code integer,
                    ip_address text,
                    user_agent text,
                    detail jsonb,
                    created_at timestamptz DEFAULT now()
                );
                CREATE INDEX IF NOT EXISTS user_activity_created_idx ON user_activity_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS user_activity_username_idx ON user_activity_logs(username);
                CREATE INDEX IF NOT EXISTS user_activity_granularity_idx ON user_activity_logs(granularity);
                CREATE INDEX IF NOT EXISTS user_activity_event_idx ON user_activity_logs(event_type);

                CREATE TABLE IF NOT EXISTS auth_migrations (
                    id text PRIMARY KEY,
                    applied_at timestamptz DEFAULT now()
                );
            ''')

            # One-time migration: purge legacy hardcoded seeded users on both local and existing server DBs
            migration_id = '2026-11-29-purge-legacy-seeded-users'
            cur.execute('SELECT 1 FROM auth_migrations WHERE id = %s', (migration_id,))
            if not cur.fetchone():
                cur.execute('DELETE FROM users WHERE username = ANY(%s)', (list(LEGACY_SEEDED_USERNAMES),))
                cur.execute('INSERT INTO auth_migrations (id) VALUES (%s)', (migration_id,))

            # Optional bootstrap for fresh databases when ADMIN_INITIAL_PASSWORD is provided via env
            admin_init_pw = os.environ.get('ADMIN_INITIAL_PASSWORD', '').strip()
            if admin_init_pw:
                cur.execute('SELECT id FROM users WHERE username = %s', ('admin',))
                if not cur.fetchone():
                    salt = generate_salt()
                    pw_hash = hash_password(admin_init_pw, salt)
                    cur.execute('''
                        INSERT INTO users (username, password_hash, salt, name, role, department, clearance_level, avatar, badge_color)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ''', (
                        'admin',
                        pw_hash,
                        salt,
                        'مدیر کل امنیت و سامانه‌های راهبردی',
                        'Chief Information Security Officer',
                        'مرکز فرماندهی و کنترل راهبردی',
                        'Level 5 (Top Secret // SCI)',
                        '🛡️',
                        'amber',
                    ))
        conn.commit()

class LoginRequest(BaseModel):
    username: str
    password: str

class CreateUserRequest(BaseModel):
    username: str
    password: str
    name: str
    role: str
    department: str
    clearance_level: str = 'Level 3 (Confidential)'
    avatar: str | None = '👤'
    badge_color: str = 'emerald'

class UserResponse(BaseModel):
    id: int
    username: str
    name: str
    role: str
    department: str
    clearance_level: str
    avatar: str | None = None
    badge_color: str | None = None
    token: str

@router.post('/login')
def login(req: LoginRequest, request: Request):
    """Authenticate user with salted PBKDF2 hash against PostgreSQL database."""
    username = req.username.strip().lower()
    password = req.password
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]

    if not username or not password:
        raise HTTPException(status_code=400, detail='نام کاربری و رمز عبور الزامی است.')

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('''
                SELECT id, username, password_hash, salt, name, role, department, clearance_level, avatar, badge_color, status
                FROM users WHERE LOWER(username) = %s
            ''', (username,))
            row = cur.fetchone()

            if not row:
                log_user_activity(
                    username=username,
                    event_type='login_failed',
                    granularity='auth',
                    method='POST',
                    path='/api/v1/auth/login',
                    status_code=401,
                    ip_address=ip_addr,
                    user_agent=user_agent,
                    detail={'reason': 'unknown_user'},
                    conn=conn,
                )
                conn.commit()
                raise HTTPException(status_code=401, detail='نام کاربری یا رمز عبور نامعتبر است.')

            user_id, uname, stored_hash, salt, name, role, dept, clearance, avatar, badge_color, user_status = row

            if user_status == 'deleted':
                log_user_activity(
                    username=uname,
                    user_id=user_id,
                    event_type='login_failed',
                    granularity='auth',
                    method='POST',
                    path='/api/v1/auth/login',
                    status_code=401,
                    ip_address=ip_addr,
                    user_agent=user_agent,
                    detail={'reason': 'account_deleted'},
                    conn=conn,
                )
                conn.commit()
                raise HTTPException(status_code=401, detail='نام کاربری یا رمز عبور نامعتبر است.')

            if user_status == 'suspended':
                log_user_activity(
                    username=uname,
                    user_id=user_id,
                    event_type='login_failed',
                    granularity='auth',
                    method='POST',
                    path='/api/v1/auth/login',
                    status_code=403,
                    ip_address=ip_addr,
                    user_agent=user_agent,
                    detail={'reason': 'account_suspended'},
                    conn=conn,
                )
                conn.commit()
                raise HTTPException(status_code=403, detail='حساب کاربری شما تعلیق شده است. با مدیر ارشد تماس بگیرید.')

            is_valid = verify_password(password, salt, stored_hash)

            if not is_valid:
                log_user_activity(
                    username=uname,
                    user_id=user_id,
                    event_type='login_failed',
                    granularity='auth',
                    method='POST',
                    path='/api/v1/auth/login',
                    status_code=401,
                    ip_address=ip_addr,
                    user_agent=user_agent,
                    detail={'reason': 'invalid_password'},
                    conn=conn,
                )
                conn.commit()
                raise HTTPException(status_code=401, detail='نام کاربری یا رمز عبور نامعتبر است.')

            # Update last_login and create tracked session
            now = datetime.now(timezone.utc)
            expires_at = now + timedelta(hours=SESSION_TTL_HOURS)
            session_token = secrets.token_urlsafe(32)
            cur.execute('UPDATE users SET last_login = %s WHERE id = %s', (now, user_id))
            cur.execute('''
                INSERT INTO user_sessions (token_hash, user_id, username, expires_at)
                VALUES (%s, %s, %s, %s)
            ''', (hash_token(session_token), user_id, uname, expires_at))
            log_user_activity(
                username=uname,
                user_id=user_id,
                event_type='login',
                granularity='auth',
                method='POST',
                path='/api/v1/auth/login',
                status_code=200,
                ip_address=ip_addr,
                user_agent=user_agent,
                conn=conn,
            )
            conn.commit()

            return {
                "success": True,
                "user": {
                    "id": user_id,
                    "username": uname,
                    "name": name,
                    "role": role,
                    "department": dept,
                    "clearance_level": clearance,
                    "avatar": avatar,
                    "badge_color": badge_color
                },
                "token": session_token
            }

@router.get('/me')
def get_me(request: Request):
    """Validate current session token and return active user profile."""
    user = get_user_from_token(extract_token(request))
    if not user:
        raise HTTPException(status_code=401, detail='نشست کاربری منقضی شده یا معتبر نیست.')
    return {'authenticated': True, 'user': user}

@router.post('/logout')
def logout(request: Request):
    """Revoke current session token and record logout activity."""
    token = extract_token(request)
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]
    user = get_user_from_token(token)
    if token:
        with psycopg.connect(DSN) as conn:
            with conn.cursor() as cur:
                cur.execute('''
                    UPDATE user_sessions
                    SET revoked_at = now()
                    WHERE token_hash = %s AND revoked_at IS NULL
                ''', (hash_token(token),))
            if user:
                log_user_activity(
                    username=user['username'],
                    user_id=user['id'],
                    event_type='logout',
                    granularity='auth',
                    method='POST',
                    path='/api/v1/auth/logout',
                    status_code=200,
                    ip_address=ip_addr,
                    user_agent=user_agent,
                    conn=conn,
                )
            conn.commit()
    return {'success': True}

@router.post('/users')
def create_user(req: CreateUserRequest, request: Request):
    """Create a new institutional user account (admin only)."""
    admin = require_admin(request)
    username = req.username.strip().lower()
    if not USERNAME_RE.match(username):
        raise HTTPException(
            status_code=400,
            detail='نام کاربری باید بین ۳ تا ۳۲ کاراکتر و شامل حروف کوچک انگلیسی، عدد، نقطه، خط تیره یا زیرخط باشد.'
        )
    if len(req.password) < 8:
        raise HTTPException(status_code=400, detail='رمز عبور باید حداقل ۸ کاراکتر باشد.')
    name = req.name.strip()
    role = req.role.strip()
    department = req.department.strip()
    if not name or not role or not department:
        raise HTTPException(status_code=400, detail='نام، نقش و دپارتمان الزامی است.')

    salt = generate_salt()
    pw_hash = hash_password(req.password, salt)
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT id, status FROM users WHERE LOWER(username) = %s', (username,))
            existing_user = cur.fetchone()
            if existing_user:
                if existing_user[1] == 'deleted':
                    raise HTTPException(status_code=409, detail='این نام کاربری متعلق به یک حساب حذف‌شده است و برای حفظ یکپارچگی لاگ‌ها قابل استفاده مجدد نیست.')
                raise HTTPException(status_code=409, detail='این نام کاربری قبلاً ثبت شده است.')
            cur.execute('''
                INSERT INTO users (username, password_hash, salt, name, role, department, clearance_level, avatar, badge_color)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, username, name, role, department, clearance_level, avatar, badge_color, created_at
            ''', (
                username,
                pw_hash,
                salt,
                name,
                role,
                department,
                req.clearance_level.strip() or 'Level 3 (Confidential)',
                (req.avatar or '👤').strip() or '👤',
                req.badge_color.strip() or 'emerald',
            ))
            created = cur.fetchone()
        log_user_activity(
            username=admin['username'],
            user_id=admin['id'],
            event_type='user_created',
            granularity='admin',
            method='POST',
            path='/api/v1/auth/users',
            status_code=201,
            ip_address=ip_addr,
            user_agent=user_agent,
            detail={'target_username': username, 'role': role, 'clearance_level': req.clearance_level},
            conn=conn,
        )
        conn.commit()

    return {
        'success': True,
        'user': {
            'id': created[0],
            'username': created[1],
            'name': created[2],
            'role': created[3],
            'department': created[4],
            'clearance_level': created[5],
            'avatar': created[6],
            'badge_color': created[7],
            'created_at': created[8],
        }
    }

class ChangePasswordRequest(BaseModel):
    username: str
    new_password: str

@router.post('/users/password')
def change_user_password(req: ChangePasswordRequest, request: Request):
    """Change password for any user including admin (admin only)."""
    admin = require_admin(request)
    target_username = req.username.strip().lower()
    if not target_username:
        raise HTTPException(status_code=400, detail='نام کاربری الزامی است.')
    if len(req.new_password) < 8:
        raise HTTPException(status_code=400, detail='رمز عبور باید حداقل ۸ کاراکتر باشد.')

    salt = generate_salt()
    pw_hash = hash_password(req.new_password, salt)
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]
    current_token = extract_token(request)
    current_token_hash = hash_token(current_token) if current_token else None

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT id, username FROM users WHERE LOWER(username) = %s', (target_username,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail='کاربر مورد نظر یافت نشد.')
            target_id, uname = row

            cur.execute(
                'UPDATE users SET password_hash = %s, salt = %s WHERE id = %s',
                (pw_hash, salt, target_id),
            )
            # Revoke active sessions for the target user (keep admin's current session if changing own password)
            if uname == admin['username'] and current_token_hash:
                cur.execute(
                    'UPDATE user_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL AND token_hash != %s',
                    (target_id, current_token_hash),
                )
            else:
                cur.execute(
                    'UPDATE user_sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL',
                    (target_id,),
                )
        log_user_activity(
            username=admin['username'],
            user_id=admin['id'],
            event_type='password_changed',
            granularity='admin',
            method='POST',
            path='/api/v1/auth/users/password',
            status_code=200,
            ip_address=ip_addr,
            user_agent=user_agent,
            detail={'target_username': uname},
            conn=conn,
        )
        conn.commit()

    return {'success': True, 'username': uname}

@router.post('/users/{target_username}/suspend')
def suspend_user(target_username: str, request: Request):
    """Suspend an active user account and revoke all of its sessions (admin only)."""
    admin = require_admin(request)
    uname = target_username.strip().lower()
    if uname == 'admin' or uname == admin['username']:
        raise HTTPException(status_code=400, detail='امکان تعلیق حساب مدیر ارشد (admin) وجود ندارد.')
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT id, username, status FROM users WHERE LOWER(username) = %s', (uname,))
            row = cur.fetchone()
            if not row or row[2] == 'deleted':
                raise HTTPException(status_code=404, detail='کاربر مورد نظر یافت نشد.')
            if row[2] == 'suspended':
                return {'success': True, 'username': row[1], 'status': 'suspended'}
            cur.execute('''
                UPDATE users
                SET status = 'suspended', suspended_at = now(), suspended_by = %s
                WHERE id = %s
            ''', (admin['username'], row[0]))
            cur.execute('''
                UPDATE user_sessions
                SET revoked_at = now()
                WHERE user_id = %s AND revoked_at IS NULL
            ''', (row[0],))
        log_user_activity(
            username=admin['username'],
            user_id=admin['id'],
            event_type='user_suspended',
            granularity='admin',
            method='POST',
            path=f'/api/v1/auth/users/{row[1]}/suspend',
            status_code=200,
            ip_address=ip_addr,
            user_agent=user_agent,
            detail={'target_username': row[1], 'target_user_id': row[0]},
            conn=conn,
        )
        conn.commit()
    return {'success': True, 'username': row[1], 'status': 'suspended'}


@router.post('/users/{target_username}/reactivate')
def reactivate_user(target_username: str, request: Request):
    """Reactivate a suspended user account (admin only). Deleted accounts cannot be reactivated."""
    admin = require_admin(request)
    uname = target_username.strip().lower()
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT id, username, status FROM users WHERE LOWER(username) = %s', (uname,))
            row = cur.fetchone()
            if not row or row[2] == 'deleted':
                raise HTTPException(status_code=404, detail='کاربر مورد نظر یافت نشد یا حذف شده است.')
            cur.execute('''
                UPDATE users
                SET status = 'active', suspended_at = NULL, suspended_by = NULL
                WHERE id = %s
            ''', (row[0],))
        log_user_activity(
            username=admin['username'],
            user_id=admin['id'],
            event_type='user_reactivated',
            granularity='admin',
            method='POST',
            path=f'/api/v1/auth/users/{row[1]}/reactivate',
            status_code=200,
            ip_address=ip_addr,
            user_agent=user_agent,
            detail={'target_username': row[1], 'target_user_id': row[0]},
            conn=conn,
        )
        conn.commit()
    return {'success': True, 'username': row[1], 'status': 'active'}


@router.delete('/users/{target_username}')
def delete_user(target_username: str, request: Request):
    """Soft-delete a user account while preserving all historical audit logs (admin only)."""
    admin = require_admin(request)
    uname = target_username.strip().lower()
    if uname == 'admin' or uname == admin['username']:
        raise HTTPException(status_code=400, detail='امکان حذف حساب مدیر ارشد (admin) وجود ندارد.')
    ip_addr = get_client_ip(request)
    user_agent = request.headers.get('user-agent', '')[:300]

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT id, username, status FROM users WHERE LOWER(username) = %s', (uname,))
            row = cur.fetchone()
            if not row or row[2] == 'deleted':
                raise HTTPException(status_code=404, detail='کاربر مورد نظر یافت نشد.')
            cur.execute('''
                UPDATE users
                SET status = 'deleted', deleted_at = now(), deleted_by = %s, password_hash = '!DELETED!'
                WHERE id = %s
            ''', (admin['username'], row[0]))
            cur.execute('''
                UPDATE user_sessions
                SET revoked_at = now()
                WHERE user_id = %s AND revoked_at IS NULL
            ''', (row[0],))
        log_user_activity(
            username=admin['username'],
            user_id=admin['id'],
            event_type='user_deleted',
            granularity='admin',
            method='DELETE',
            path=f'/api/v1/auth/users/{row[1]}',
            status_code=200,
            ip_address=ip_addr,
            user_agent=user_agent,
            detail={'target_username': row[1], 'target_user_id': row[0]},
            conn=conn,
        )
        conn.commit()
    return {'success': True, 'username': row[1], 'status': 'deleted'}


@router.get('/users/summary')
def list_users_summary(request: Request):
    """List non-deleted registered users with public meta (admin only)."""
    require_admin(request)
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute('''
                SELECT id, username, name, role, department, clearance_level, avatar, badge_color,
                       status, suspended_at, suspended_by, created_at, last_login
                FROM users
                WHERE status != 'deleted'
                ORDER BY id ASC
            ''')
            cols = [d.name for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

@router.get('/activity')
def list_user_activity(
    request: Request,
    granularity: str = 'auth',
    username: str | None = None,
    page: int = 1,
    page_size: int = 25,
    sort_dir: str = 'desc',
):
    """Query user activity logs with server-side pagination and stable ordering (admin only).
    - auth: logins and logouts only (most general)
    - standard: auth + failed logins + admin actions + write API requests
    - detailed: all recorded events including read API requests
    """
    require_admin(request)
    if granularity not in ('auth', 'standard', 'detailed'):
        raise HTTPException(status_code=400, detail='granularity must be auth, standard, or detailed')
    if sort_dir not in ('asc', 'desc'):
        raise HTTPException(status_code=400, detail='sort_dir must be asc or desc')

    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    offset = (page - 1) * page_size

    where_clauses = []
    params: list = []

    if granularity == 'auth':
        where_clauses.append("event_type IN ('login', 'logout')")
    elif granularity == 'standard':
        where_clauses.append("(event_type IN ('login', 'logout', 'login_failed', 'user_created', 'password_changed', 'user_suspended', 'user_reactivated', 'user_deleted') OR (granularity = 'api' AND method != 'GET'))")

    if username and username.strip():
        where_clauses.append('LOWER(username) = %s')
        params.append(username.strip().lower())

    where_sql = ('WHERE ' + ' AND '.join(where_clauses)) if where_clauses else ''
    order_sql = 'ORDER BY created_at ASC, id ASC' if sort_dir == 'asc' else 'ORDER BY created_at DESC, id DESC'

    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(f'SELECT count(*)::int FROM user_activity_logs {where_sql}', params)
            total = cur.fetchone()[0]
            cur.execute(f'''
                SELECT id, user_id, username, event_type, granularity, method, path, status_code, ip_address, user_agent, detail, created_at
                FROM user_activity_logs
                {where_sql}
                {order_sql}
                LIMIT %s OFFSET %s
            ''', params + [page_size, offset])
            cols = [d.name for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        'logs': rows,
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'sort_dir': sort_dir,
        'granularity': granularity,
    }

def register_auth(app):
    """Register auth router, activity middleware, and ensure DB tables exist on startup."""
    app.include_router(router)

    @app.middleware('http')
    async def _user_activity_middleware(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if (
            path.startswith('/api/v1/')
            and path not in ('/api/v1/health', '/api/v1/auth/login', '/api/v1/auth/logout', '/api/v1/auth/activity')
        ):
            token = extract_token(request)
            if token:
                try:
                    user = get_user_from_token(token)
                    if user:
                        ev_type = 'api_read' if request.method in ('GET', 'HEAD') else 'api_write'
                        log_user_activity(
                            username=user['username'],
                            user_id=user['id'],
                            event_type=ev_type,
                            granularity='api',
                            method=request.method,
                            path=path,
                            status_code=response.status_code,
                            ip_address=get_client_ip(request),
                            user_agent=request.headers.get('user-agent', '')[:300],
                        )
                except Exception as e:
                    print(f"[Auth] Warning: Activity middleware error: {e}")
        return response

    @app.on_event('startup')
    def auth_startup():
        try:
            init_users_table()
        except Exception as e:
            print(f"[Auth] Warning: Could not initialize users table on startup: {e}")
