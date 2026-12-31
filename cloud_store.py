"""
Users, parties and uploaded files, kept in Supabase.

No Streamlit imports. The secret key is only ever used here, on the server, and
is never sent to the browser. There is deliberately no delete function: the
database refuses deletes as well (see supabase/schema.sql).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import os
import re
import threading
import time

import requests

URL_KEY = "SUPABASE_URL"
SECRET_KEY = "SUPABASE_SECRET_KEY"
ADMIN_USER_KEY = "ADMIN_USERNAME"
ADMIN_PASSWORD_KEY = "ADMIN_PASSWORD"

MAX_FILE_BYTES = 25 * 1024 * 1024
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,40}$")

_MAX_FAILS, _LOCK_SECONDS = 5, 300


class StoreError(Exception):
    """A message that is safe to show on the page."""


# -- passwords ---------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt),
                                n=2**14, r=8, p=1)
        return hmac.compare_digest(actual, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# Checked when the username does not exist, so both failures take equally long.
_DUMMY_HASH = hash_password("no such user")


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise StoreError(f"Password must be at least {MIN_PASSWORD} characters.")


class Store:
    def __init__(self, url: str, key: str) -> None:
        self._base = url.rstrip("/") + "/rest/v1/"
        self._headers = {"apikey": key, "Authorization": f"Bearer {key}"}
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _call(self, method: str, table: str, params: dict | None = None,
              body: dict | None = None) -> list[dict]:
        headers = dict(self._headers)
        if method != "GET":
            headers["Prefer"] = "return=representation"
        try:
            reply = requests.request(method, self._base + table, params=params,
                                     json=body, headers=headers, timeout=60)
        except requests.RequestException as exc:
            raise StoreError(
                "Could not reach the database. If nobody has used the dashboard "
                "for a week, the free Supabase project may be paused: open "
                "Supabase and press Restore. No data is lost.") from exc
        if reply.status_code == 409:
            raise StoreError("That name is already in use.")
        if reply.status_code in (401, 403):
            raise StoreError(f"The database refused the key. Check {SECRET_KEY}.")
        if not reply.ok:
            raise StoreError(f"Database error ({reply.status_code}). Nothing was changed.")
        return reply.json() if reply.content else []

    # -- users ---------------------------------------------------------------

    def ensure_admin(self, username: str, password: str) -> None:
        """Create the first admin, only while there are no users at all."""
        if self._call("GET", "app_users", {"select": "id", "limit": "1"}):
            return
        if not username or not password:
            raise StoreError(f"No users yet. Set {ADMIN_USER_KEY} and "
                             f"{ADMIN_PASSWORD_KEY}, then restart.")
        self.add_user(username, username, password, "admin")

    def add_user(self, username: str, display_name: str, password: str,
                 role: str = "user") -> dict:
        username = username.strip().lower()
        if not USERNAME_RE.match(username):
            raise StoreError("User ID: 3 to 40 characters, using only letters, "
                             "numbers, dot, dash or underscore.")
        check_new_password(password)
        return self._call("POST", "app_users", {"select": "id,username"}, {
            "username": username, "display_name": display_name.strip() or username,
            "password_hash": hash_password(password), "role": role})[0]

    def login(self, username: str, password: str) -> dict | None:
        username = username.strip().lower()
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._fails.get(username, []) if now - t < _LOCK_SECONDS]
            if len(recent) >= _MAX_FAILS:
                raise StoreError("Too many wrong attempts. Try again in 5 minutes.")
            # Counted before the slow check, so parallel guesses cannot slip by.
            self._fails[username] = recent + [now]
        user = self.get_user(username) if USERNAME_RE.match(username) else None
        ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
        if not (user and ok and user["active"]):
            return None
        with self._lock:
            self._fails.pop(username, None)
        return user

    def get_user(self, username: str) -> dict | None:
        rows = self._call("GET", "app_users", {"select": "*", "username": f"eq.{username}"})
        return rows[0] if rows else None

    def list_users(self) -> list[dict]:
        return self._call("GET", "app_users", {
            "select": "username,display_name,role,active,created_at", "order": "username"})

    def set_password(self, username: str, password: str) -> dict:
        check_new_password(password)
        return self._call("PATCH", "app_users", {"username": f"eq.{username}"},
                          {"password_hash": hash_password(password)})[0]

    def set_active(self, username: str, active: bool) -> None:
        self._call("PATCH", "app_users", {"username": f"eq.{username}"}, {"active": active})

    # -- parties -------------------------------------------------------------

    def list_parties(self) -> list[dict]:
        return self._call("GET", "parties", {"select": "*", "order": "name"})

    def add_party(self, name: str, profile: str, by: str) -> dict:
        name = " ".join(name.split())
        if not 1 <= len(name) <= 80:
            raise StoreError("Party name must be 1 to 80 characters.")
        return self._call("POST", "parties", None,
                          {"name": name, "profile": profile, "created_by": by})[0]

    def update_party(self, party_id: str, **changes) -> None:
        self._call("PATCH", "parties", {"id": f"eq.{party_id}"}, changes)

    # -- files ---------------------------------------------------------------

    def list_files(self, party_id: str) -> list[dict]:
        """Every upload for one party, newest first, without the contents."""
        return self._call("GET", "party_files", {
            "select": "id,slot,filename,size_bytes,sha256,uploaded_by,uploaded_at",
            "party_id": f"eq.{party_id}", "order": "id.desc"})

    def save_file(self, party_id: str, slot: str, filename: str, payload: bytes,
                  by: str) -> None:
        if len(payload) > MAX_FILE_BYTES:
            raise StoreError("File is larger than 25 MB, so it was not saved.")
        digest = hashlib.sha256(payload).hexdigest()
        latest = self._call("GET", "party_files", {
            "select": "sha256", "party_id": f"eq.{party_id}", "slot": f"eq.{slot}",
            "order": "id.desc", "limit": "1"})
        if latest and latest[0]["sha256"] == digest:
            return
        self._call("POST", "party_files", {"select": "id"}, {
            "party_id": party_id, "slot": slot, "filename": filename,
            "size_bytes": len(payload), "sha256": digest,
            "content_gz": "\\x" + gzip.compress(payload).hex(), "uploaded_by": by})

    def read_file(self, party_id: str, file_id: int) -> bytes:
        rows = self._call("GET", "party_files", {
            "select": "content_gz,sha256", "id": f"eq.{file_id}",
            "party_id": f"eq.{party_id}"})
        if not rows:
            raise StoreError("That file was not found for this party.")
        payload = gzip.decompress(bytes.fromhex(rows[0]["content_gz"][2:]))
        if hashlib.sha256(payload).hexdigest() != rows[0]["sha256"]:
            raise StoreError("The stored file failed its integrity check.")
        return payload
