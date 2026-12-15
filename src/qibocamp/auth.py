"""Authentication, user roles, and invitation token management for qibocamp."""

from datetime import datetime, timedelta, timezone
import functools
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import uuid

import jwt

from qibocamp import config
from qibocamp.models import UserRole

_AUTH_ENABLED: bool | None = None


def is_auth_enabled() -> bool:
    """Check whether authentication and role enforcement is active."""
    global _AUTH_ENABLED
    if _AUTH_ENABLED is not None:
        return _AUTH_ENABLED
    env_val = os.environ.get("QIBOCAMP_AUTH_ENABLED", "").strip().lower()
    return env_val in ("1", "true", "yes", "on", "enable", "enabled")


def set_auth_enabled(val: bool | None) -> None:
    """Manually override authentication activation."""
    global _AUTH_ENABLED
    _AUTH_ENABLED = val


def get_auth_file(*, create: bool = True) -> Path:
    """Return path to auth.json file."""
    custom = os.environ.get("QIBOCAMP_AUTH_FILE")
    if custom:
        p = Path(custom)
        if create:
            p.parent.mkdir(parents=True, exist_ok=True)
        return p
    return config.get_config_dir(create=create) / "auth.json"


class AuthStoreError(RuntimeError):
    """auth.json cannot be read as ours: answered as an error, never replaced."""


# One writer at a time, and a reader never sees a write half done: every
# read-modify-write of the store holds this lock, so an invitation used twice
# at once registers one account.
_LOCK = threading.RLock()


def store_lock() -> threading.RLock:
    """The lock of the store, for a sequence of reads and writes that must not interleave."""
    return _LOCK


def locked(function):
    """Run a read-modify-write of the store under the lock."""

    @functools.wraps(function)
    def run(*args, **kwargs):
        with _LOCK:
            return function(*args, **kwargs)

    return run


@locked
def load_auth_data() -> dict:
    """Load users and invitations from auth file.

    A missing file is a new store; one that is not valid JSON, or of another
    format, is an error rather than an empty store, which the next write
    would put in its place — every account, and the signing key, gone.
    """
    fpath = get_auth_file()
    if not fpath.exists():
        initial = {
            "version": config.CONFIG_VERSION,
            "secret_key": secrets.token_hex(32),
            "users": [],
            "invites": [],
        }
        save_auth_data(initial)
        return initial
    try:
        data = json.loads(fpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as error:
        raise AuthStoreError(f"'{fpath}' cannot be read ({error}); it is left as it is.") from error
    if not isinstance(data, dict) or not config.is_compatible(data):
        raise AuthStoreError(str(config.IncompatibleConfig(fpath, config.declared_version(data))))
    data.setdefault("users", [])
    data.setdefault("invites", [])
    if not data.get("secret_key"):
        data["secret_key"] = secrets.token_hex(32)
        save_auth_data(data)
    return data


@locked
def save_auth_data(data: dict) -> None:
    """Persist users and invitations to auth file, for its owner's eyes only."""
    fpath = get_auth_file()
    config.guard_write(fpath)
    data.setdefault("version", config.CONFIG_VERSION)
    config.write_document(fpath, data, private=True)


# --- Password Hashing & Verification ---
def hash_password(password: str) -> str:
    """Hash password with PBKDF2-HMAC-SHA256 and unique random salt."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
    )
    return f"{salt}${dk.hex()}"


def verify_password(password: str, hashed: str) -> bool:
    """Verify password against stored salt and PBKDF2 hash."""
    if not hashed or "$" not in hashed:
        return False
    salt, key_hex = hashed.split("$", 1)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
    )
    return secrets.compare_digest(dk.hex(), key_hex)


# --- JWT Access Tokens ---
def get_jwt_secret() -> str:
    """Get secret key for signing JWTs."""
    data = load_auth_data()
    return data.get("secret_key") or "insecure-default-key"


def create_access_token(user: dict, expires_delta: timedelta | None = None) -> str:
    """Generate a signed JWT for the specified user."""
    secret = get_jwt_secret()
    now = datetime.now(timezone.utc)
    exp = now + (expires_delta or timedelta(days=7))
    payload = {
        "sub": user["id"],
        "username": user["username"],
        "role": user["role"],
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_access_token(token: str) -> dict | None:
    """Decode and validate a JWT access token."""
    try:
        secret = get_jwt_secret()
        payload = jwt.decode(token, secret, algorithms=["HS256"])
        return payload
    except jwt.PyJWTError:
        return None


# --- User Management ---
def list_users() -> list[dict]:
    """List all registered users without sensitive password hashes."""
    data = load_auth_data()
    result = []
    for u in data.get("users", []):
        result.append(
            {
                "id": u["id"],
                "username": u["username"],
                "role": u["role"],
                "created_at": u.get("created_at", ""),
            }
        )
    return result


def get_user_by_id(user_id: str) -> dict | None:
    """Get user by unique ID."""
    data = load_auth_data()
    for u in data.get("users", []):
        if u["id"] == user_id:
            return u
    return None


def get_user_by_username(username: str) -> dict | None:
    """Get user by username (case-insensitive lookup)."""
    data = load_auth_data()
    clean = username.strip().lower()
    for u in data.get("users", []):
        if u["username"].strip().lower() == clean:
            return u
    return None


@locked
def create_user(username: str, password: str, role: str) -> dict:
    """Create and persist a new user."""
    clean_username = username.strip()
    if not clean_username:
        raise ValueError("Username cannot be empty")
    if len(password) < 4:
        raise ValueError("Password must be at least 4 characters long")

    valid_roles = {UserRole.VIEWER.value, UserRole.EDITOR.value, UserRole.ADMIN.value}
    norm_role = role.strip().lower()
    if norm_role not in valid_roles:
        raise ValueError(f"Invalid role '{role}'. Must be one of {valid_roles}")

    data = load_auth_data()
    for u in data.get("users", []):
        if u["username"].strip().lower() == clean_username.lower():
            raise ValueError(f"Username '{clean_username}' is already taken")

    new_user = {
        "id": f"usr-{uuid.uuid4().hex[:10]}",
        "username": clean_username,
        "password_hash": hash_password(password),
        "role": norm_role,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    data.setdefault("users", []).append(new_user)
    save_auth_data(data)
    return {
        "id": new_user["id"],
        "username": new_user["username"],
        "role": new_user["role"],
        "created_at": new_user["created_at"],
    }


@locked
def update_user_role(user_id: str, new_role: str) -> dict:
    """Update role for an existing user."""
    valid_roles = {UserRole.VIEWER.value, UserRole.EDITOR.value, UserRole.ADMIN.value}
    norm_role = new_role.strip().lower()
    if norm_role not in valid_roles:
        raise ValueError(f"Invalid role '{new_role}'. Must be one of {valid_roles}")

    data = load_auth_data()
    users = data.get("users", [])
    target = None
    for u in users:
        if u["id"] == user_id:
            target = u
            break

    if not target:
        raise ValueError("User not found")

    # Prevent demoting the only admin
    if target["role"] == UserRole.ADMIN.value and norm_role != UserRole.ADMIN.value:
        admin_count = sum(1 for u in users if u["role"] == UserRole.ADMIN.value)
        if admin_count <= 1:
            raise ValueError("Cannot demote the only remaining administrator")

    target["role"] = norm_role
    save_auth_data(data)
    return {
        "id": target["id"],
        "username": target["username"],
        "role": target["role"],
        "created_at": target.get("created_at", ""),
    }


@locked
def delete_user(user_id: str) -> bool:
    """Delete a user account."""
    data = load_auth_data()
    users = data.get("users", [])
    target = None
    for u in users:
        if u["id"] == user_id:
            target = u
            break

    if not target:
        return False

    # Prevent deleting the only admin
    if target["role"] == UserRole.ADMIN.value:
        admin_count = sum(1 for u in users if u["role"] == UserRole.ADMIN.value)
        if admin_count <= 1:
            raise ValueError("Cannot delete the only remaining administrator")

    data["users"] = [u for u in users if u["id"] != user_id]
    save_auth_data(data)
    return True


def authenticate_user(username: str, password: str) -> dict | None:
    """Verify username and password, returning user dict if valid."""
    user = get_user_by_username(username)
    if not user:
        return None
    if not verify_password(password, user.get("password_hash", "")):
        return None
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "created_at": user.get("created_at", ""),
    }


# --- Invitation Management ---
def list_invites() -> list[dict]:
    """List all pending/valid invitation tokens."""
    data = load_auth_data()
    now = datetime.now(timezone.utc)
    valid_invites = []
    for inv in data.get("invites", []):
        if inv.get("expires_at"):
            try:
                exp = datetime.fromisoformat(inv["expires_at"])
                if now > exp:
                    continue
            except (ValueError, TypeError):
                pass
        valid_invites.append(inv)
    return valid_invites


def get_invite(token: str) -> dict | None:
    """Find invite by token."""
    data = load_auth_data()
    for inv in data.get("invites", []):
        if inv["token"] == token:
            return inv
    return None


def validate_invite(token: str) -> tuple[bool, str, dict | None]:
    """Check if invite token exists and has not expired or exceeded max uses."""
    clean_token = token.strip()
    if not clean_token:
        return False, "Token is empty", None

    inv = get_invite(clean_token)
    if not inv:
        return False, "Invitation token not found", None

    if inv.get("expires_at"):
        try:
            exp = datetime.fromisoformat(inv["expires_at"])
            if datetime.now(timezone.utc) > exp:
                return False, "Invitation token has expired", None
        except (ValueError, TypeError):
            pass

    max_uses = inv.get("max_uses")
    used = inv.get("used_count", 0)
    if max_uses is not None and used >= max_uses:
        return False, "Invitation token has already been fully used", None

    return True, "Valid", inv


def list_admins() -> list[dict]:
    """List all registered users with the administrator role."""
    data = load_auth_data()
    result = []
    for u in data.get("users", []):
        if u.get("role") == UserRole.ADMIN.value:
            result.append(
                {
                    "id": u["id"],
                    "username": u["username"],
                    "role": u["role"],
                    "created_at": u.get("created_at", ""),
                }
            )
    return result


@locked
def reset_user_password(username: str, new_password: str) -> dict:
    """Reset the password for an existing user."""
    clean_username = username.strip()
    if len(new_password) < 4:
        raise ValueError("Password must be at least 4 characters long")

    data = load_auth_data()
    target = None
    for u in data.get("users", []):
        if u["username"].strip().lower() == clean_username.lower():
            target = u
            break

    if not target:
        raise ValueError(f"User '{clean_username}' not found")

    target["password_hash"] = hash_password(new_password)
    save_auth_data(data)
    return {
        "id": target["id"],
        "username": target["username"],
        "role": target["role"],
        "created_at": target.get("created_at", ""),
    }


@locked
def create_password_reset(user_id: str, created_by: str = "admin") -> dict:
    """Generate a password reset token for a user."""
    data = load_auth_data()
    users = data.get("users", [])
    
    target_user = None
    for u in users:
        if u["id"] == user_id:
            target_user = u
            break
    
    if not target_user:
        raise ValueError(f"User with ID '{user_id}' not found")
    
    token = secrets.token_urlsafe(24)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(hours=24)).isoformat()
    
    reset = {
        "token": token,
        "user_id": user_id,
        "username": target_user["username"],
        "expires_at": expires_at,
        "created_at": now.isoformat(),
        "created_by": created_by,
        "uses_count": 0,
    }
    
    data.setdefault("password_resets", []).append(reset)
    save_auth_data(data)
    return reset


def list_password_resets() -> list[dict]:
    """List all pending/valid password reset tokens."""
    data = load_auth_data()
    now = datetime.now(timezone.utc)
    valid_resets = []
    for reset in data.get("password_resets", []):
        if reset.get("expires_at"):
            try:
                exp = datetime.fromisoformat(reset["expires_at"])
                if now > exp:
                    continue
            except (ValueError, TypeError):
                pass
        valid_resets.append(reset)
    return valid_resets


def get_password_reset(token: str) -> dict | None:
    """Find password reset by token."""
    data = load_auth_data()
    for reset in data.get("password_resets", []):
        if reset["token"] == token:
            return reset
    return None


def validate_password_reset(token: str) -> tuple[bool, dict | None]:
    """Check if password reset token exists and has not expired."""
    clean_token = token.strip()
    if not clean_token:
        return False, None
    
    reset = get_password_reset(clean_token)
    if not reset:
        return False, None
    
    if reset.get("expires_at"):
        try:
            exp = datetime.fromisoformat(reset["expires_at"])
            if datetime.now(timezone.utc) > exp:
                return False, None
        except (ValueError, TypeError):
            pass
    
    return True, reset


@locked
def delete_password_reset(token: str) -> bool:
    """Revoke/delete a password reset token."""
    data = load_auth_data()
    resets = data.get("password_resets", [])
    initial_len = len(resets)
    data["password_resets"] = [r for r in resets if r["token"] != token]
    if len(data["password_resets"]) < initial_len:
        save_auth_data(data)
        return True
    return False


@locked
def create_invite(
    role: str = "viewer",
    expires_in_hours: int | None = 168,
    max_uses: int | None = None,
    created_by: str = "admin",
    target_username: str | None = None,
) -> dict:
    """Generate a new invitation token."""
    valid_roles = {UserRole.VIEWER.value, UserRole.EDITOR.value, UserRole.ADMIN.value}
    norm_role = role.strip().lower()
    if norm_role not in valid_roles:
        raise ValueError(f"Invalid role '{role}'. Must be one of {valid_roles}")

    token = secrets.token_urlsafe(24)
    now = datetime.now(timezone.utc)
    expires_at = (
        (now + timedelta(hours=expires_in_hours)).isoformat()
        if (expires_in_hours is not None and expires_in_hours > 0)
        else None
    )

    invite = {
        "token": token,
        "role": norm_role,
        "target_username": target_username.strip() if target_username else None,
        "expires_at": expires_at,
        "created_at": now.isoformat(),
        "created_by": created_by,
        "used_count": 0,
        "max_uses": max_uses,
    }

    data = load_auth_data()
    data.setdefault("invites", []).append(invite)
    save_auth_data(data)
    return invite


@locked
def regenerate_admin_invite(
    username: str | None = None,
    expires_in_hours: int | None = 168,
) -> dict:
    """Regenerate an invitation token for an administrator account.

    If username is specified:
      Validates that the administrator exists and revokes any prior pending invites
      for that specific administrator before creating a new single-use invite.
    If username is None:
      If no users exist in the database, generates an initial admin invite.
      Otherwise raises ValueError indicating a specific administrator must be specified.
    """
    data = load_auth_data()
    users = data.get("users", [])

    if not username:
        if not users:
            return create_invite(
                role=UserRole.ADMIN.value,
                expires_in_hours=expires_in_hours,
                max_uses=1,
                created_by="system",
            )
        raise ValueError("Username must be specified when users already exist")

    clean_username = username.strip()
    target_user = None
    for u in users:
        if u["username"].strip().lower() == clean_username.lower():
            target_user = u
            break

    if not target_user:
        raise ValueError(f"Administrator user '{clean_username}' not found")

    if target_user.get("role") != UserRole.ADMIN.value:
        raise ValueError(
            f"User '{clean_username}' is not an administrator (role: {target_user.get('role')})"
        )

    # Revoke any prior pending invites for this specific admin
    invites = data.get("invites", [])
    data["invites"] = [
        inv
        for inv in invites
        if (inv.get("target_username") or "").strip().lower() != clean_username.lower()
    ]
    save_auth_data(data)

    return create_invite(
        role=UserRole.ADMIN.value,
        expires_in_hours=expires_in_hours,
        max_uses=1,
        created_by="admin-cli",
        target_username=target_user["username"],
    )


@locked
def use_invite(token: str) -> dict | None:
    """Record usage of an invitation token."""
    data = load_auth_data()
    invites = data.get("invites", [])
    target = None
    for inv in invites:
        if inv["token"] == token:
            target = inv
            break

    if not target:
        return None

    target["used_count"] = target.get("used_count", 0) + 1
    # If single-use or reached max uses, remove it
    max_uses = target.get("max_uses")
    if max_uses is not None and target["used_count"] >= max_uses:
        data["invites"] = [i for i in invites if i["token"] != token]

    save_auth_data(data)
    return target


@locked
def delete_invite(token: str) -> bool:
    """Revoke/delete an invitation token."""
    data = load_auth_data()
    invites = data.get("invites", [])
    initial_len = len(invites)
    data["invites"] = [i for i in invites if i["token"] != token]
    if len(data["invites"]) < initial_len:
        save_auth_data(data)
        return True
    return False


def create_initial_admin_invite_if_needed() -> str | None:
    """If auth is enabled and no users exist, ensure an initial admin invite is present."""
    data = load_auth_data()
    if data.get("users"):
        return None

    # Check for existing valid admin invite
    for inv in data.get("invites", []):
        if inv.get("role") == UserRole.ADMIN.value:
            valid, _, _ = validate_invite(inv["token"])
            if valid:
                return inv["token"]

    # Generate an initial admin invite with 30 days or unlimited expiration
    invite = create_invite(
        role=UserRole.ADMIN.value,
        expires_in_hours=720,  # 30 days
        max_uses=1,
        created_by="system",
    )
    return invite["token"]


# --- Uploads: who may send reports to this server -------------------------------
# Kept with the users, in auth.json. Administrators may always; beyond them,
# the policy opens it to editors, or to every signed-in user, and `users`
# names further individuals. A server without authentication accepts every
# upload: whoever reaches it may write to it anyway.
UPLOAD_POLICIES = ("admins", "editors", "viewers")


def get_upload_policy() -> dict:
    """The upload policy: `policy` among UPLOAD_POLICIES, and the ids of `users` allowed beyond it."""
    stored = load_auth_data().get("uploads") or {}
    policy = stored.get("policy") if stored.get("policy") in UPLOAD_POLICIES else "admins"
    users = [user for user in stored.get("users") or [] if isinstance(user, str)]
    return {"policy": policy, "users": users}


@locked
def set_upload_policy(policy: str, users: list[str]) -> dict:
    """Change who may upload; unknown users are left out."""
    if policy not in UPLOAD_POLICIES:
        raise ValueError(f"Invalid upload policy '{policy}'. Must be one of {UPLOAD_POLICIES}")
    data = load_auth_data()
    known = {user["id"] for user in data.get("users", [])}
    data["uploads"] = {"policy": policy, "users": [user for user in dict.fromkeys(users) if user in known]}
    save_auth_data(data)
    return get_upload_policy()


def may_upload(user: dict | None) -> bool:
    """Whether this caller may send reports here."""
    if not is_auth_enabled():
        return True
    if not user:
        return False
    if user.get("role") == UserRole.ADMIN.value:
        return True
    upload = get_upload_policy()
    if user.get("id") in upload["users"]:
        return True
    if upload["policy"] == "viewers":
        return True
    return upload["policy"] == "editors" and user.get("role") == UserRole.EDITOR.value


# --- Upload tickets: one upload, for one user, within minutes ---
#
# What a server hands a user who may upload to it, for another server — the
# one the report is on — to send it there directly, the dashboard relaying
# nothing but the ticket. A ticket opens `POST /api/uploads` once, and
# nothing else: it is signed with a key of its own, derived from the
# server's, so that it never passes for an access token, and its id is
# spent as it is used. Spent ids are kept in memory, until the ticket would
# have expired anyway: the server is a single process.
TICKET_TTL = timedelta(minutes=5)
TICKET_SCOPE = "upload"
_SPENT_TICKETS: dict[str, int] = {}
_TICKETS_LOCK = threading.Lock()


def _ticket_key() -> str:
    return hashlib.sha256(f"qibocamp-upload-ticket:{get_jwt_secret()}".encode()).hexdigest()


def create_upload_ticket(user: dict, max_bytes: int) -> str:
    """A ticket for one upload of at most `max_bytes`, by `user`, within TICKET_TTL."""
    now = datetime.now(timezone.utc)
    payload = {
        "scope": TICKET_SCOPE,
        "sub": user["id"],
        "jti": uuid.uuid4().hex,
        "max": int(max_bytes),
        "iat": int(now.timestamp()),
        "exp": int((now + TICKET_TTL).timestamp()),
    }
    return jwt.encode(payload, _ticket_key(), algorithm="HS256")


def redeem_upload_ticket(ticket: str) -> dict | None:
    """The claims of a valid ticket, spending it; None for one forged, expired or spent."""
    try:
        claims = jwt.decode(ticket, _ticket_key(), algorithms=["HS256"], options={"require": ["exp", "jti", "sub"]})
    except jwt.PyJWTError:
        return None
    if claims.get("scope") != TICKET_SCOPE:
        return None
    now = int(datetime.now(timezone.utc).timestamp())
    with _TICKETS_LOCK:
        for spent, expiry in list(_SPENT_TICKETS.items()):
            if expiry < now:
                del _SPENT_TICKETS[spent]
        if claims["jti"] in _SPENT_TICKETS:
            return None
        _SPENT_TICKETS[claims["jti"]] = int(claims["exp"])
    return claims
