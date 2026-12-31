"""Login, party picker and user management for the hosted, multi-user mode."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pandas as pd
import streamlit as st

import PNL
import cloud_store as cs

HERE = Path(__file__).resolve().parent


def _setting(key: str) -> str:
    return PNL.load_setting(key, HERE)


def enabled() -> bool:
    """
    True when Supabase is configured. Half a configuration, or none at all on
    Render, stops the page: falling back to local mode there would publish the
    dashboard with no login.
    """
    url, key = _setting(cs.URL_KEY), _setting(cs.SECRET_KEY)
    if url and key:
        return True
    if url or key or os.environ.get("RENDER"):
        st.error(f"Setup is not finished: set both {cs.URL_KEY} and {cs.SECRET_KEY}.")
        st.stop()
    return False


@st.cache_resource(show_spinner=False)
def _store(url: str, key: str) -> cs.Store:
    store = cs.Store(url, key)
    store.ensure_admin(_setting(cs.ADMIN_USER_KEY), _setting(cs.ADMIN_PASSWORD_KEY))
    return store


def store() -> cs.Store:
    try:
        return _store(_setting(cs.URL_KEY), _setting(cs.SECRET_KEY))
    except cs.StoreError as exc:
        st.error(str(exc))
        st.stop()


def _stamp(user: dict) -> str:
    return hashlib.sha256(user["password_hash"].encode()).hexdigest()


@st.cache_data(ttl=30, max_entries=100, show_spinner=False)
def _current(username: str) -> dict | None:
    user = store().get_user(username)
    if not user or not user["active"]:
        return None
    return {"username": user["username"], "display_name": user["display_name"],
            "role": user["role"], "stamp": _stamp(user)}


def require_login() -> dict:
    """Return the signed-in user, or draw the login form and stop."""
    db = store()
    session = st.session_state.get("_user")
    if session:
        # Re-checked, so a disabled user or a changed password ends old sessions.
        try:
            user = _current(session["username"])
        except cs.StoreError as exc:
            st.error(str(exc))
            st.stop()
        if user and user["stamp"] == session["stamp"]:
            return user
        st.session_state.clear()

    st.title("D2C Profitability")
    with st.form("login"):
        username = st.text_input("User ID")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in", type="primary"):
            try:
                found = db.login(username, password)
                if found:
                    st.session_state["_user"] = {"username": found["username"],
                                                 "stamp": _stamp(found)}
                    _current.clear()
                    st.rerun()
                st.error("Wrong user ID or password.")
            except cs.StoreError as exc:
                st.error(str(exc))
    st.stop()


def account_panel(user: dict) -> None:
    st.sidebar.caption(f"Signed in as **{user['display_name']}**")
    if st.sidebar.button("Log out"):
        st.session_state.clear()
        st.rerun()
    with st.sidebar.expander("Change my password"):
        with st.form("own_password", clear_on_submit=True):
            old = st.text_input("Current password", type="password")
            new = st.text_input("New password", type="password")
            if st.form_submit_button("Change password"):
                try:
                    if not store().login(user["username"], old):
                        st.error("Current password is wrong.")
                    else:
                        saved = store().set_password(user["username"], new)
                        st.session_state["_user"]["stamp"] = _stamp(saved)
                        _current.clear()
                        st.success("Password changed.")
                except cs.StoreError as exc:
                    st.error(str(exc))
    if user["role"] == "admin":
        _admin_panel(user)


def _admin_panel(user: dict) -> None:
    with st.sidebar.expander("Manage users"):
        with st.form("add_user", clear_on_submit=True):
            st.markdown("**Add a user**")
            name = st.text_input("Name")
            username = st.text_input("New user ID")
            password = st.text_input("Password for the new user", type="password")
            admin = st.checkbox("Can manage users (admin)")
            if st.form_submit_button("Add user"):
                try:
                    added = store().add_user(username, name, password,
                                             "admin" if admin else "user")
                    st.success(f"Added {added['username']}.")
                except cs.StoreError as exc:
                    st.error(str(exc))
        try:
            users = store().list_users()
        except cs.StoreError as exc:
            st.error(str(exc))
            return
        for row in users:
            st.text(f"{row['username']} · {row['role']}"
                    + ("" if row["active"] else " · disabled"))
        others = {r["username"]: r for r in users if r["username"] != user["username"]}
        if not others:
            return
        picked = st.selectbox("Change a user", list(others))
        with st.form("reset_password", clear_on_submit=True):
            new = st.text_input("Set a new password", type="password")
            if st.form_submit_button("Reset password"):
                try:
                    store().set_password(picked, new)
                    _current.clear()
                    st.success("Password reset.")
                except cs.StoreError as exc:
                    st.error(str(exc))
        active = others[picked]["active"]
        if st.button("Disable login" if active else "Enable login"):
            try:
                store().set_active(picked, not active)
                _current.clear()
                st.rerun()
            except cs.StoreError as exc:
                st.error(str(exc))


@st.cache_data(ttl=15, max_entries=1, show_spinner=False)
def _parties() -> list[dict]:
    return store().list_parties()


@st.cache_data(ttl=15, max_entries=50, show_spinner=False)
def _files(party_id: str) -> list[dict]:
    return store().list_files(party_id)


def pick_party(user: dict, box) -> dict:
    """The party every number on the page belongs to. Stops until one is chosen."""
    try:
        parties = {p["id"]: p for p in _parties()}
    except cs.StoreError as exc:
        st.error(str(exc))
        st.stop()
    # Set by "Add party" on the previous run; a widget's own state cannot be
    # changed after it is drawn.
    added = st.session_state.pop("_new_party", None)
    if added in parties:
        st.session_state["party"] = added
    party_id = box.selectbox(
        "Party", list(parties), index=None, key="party",
        format_func=lambda i: parties[i]["name"] if i in parties else "",
        placeholder="Select a party")
    with box.expander("Add a party", expanded=not parties):
        with st.form("add_party", clear_on_submit=True):
            name = st.text_input("Party name")
            profile = st.selectbox("Files come from", list(PNL.PROFILES),
                                   format_func=lambda p: PNL.PROFILES[p]["label"])
            if st.form_submit_button("Add party"):
                try:
                    new = store().add_party(name, profile, user["username"])
                    _parties.clear()
                    st.session_state["_new_party"] = new["id"]
                    st.rerun()
                except cs.StoreError as exc:
                    st.error(str(exc))
    if party_id not in parties:
        st.title("D2C Profitability")
        st.info("Select a party in the sidebar to see its data."
                if parties else "Add your first party in the sidebar.")
        st.stop()
    return parties[party_id]


def save_accounts(party: dict, accounts: str) -> None:
    store().update_party(party["id"], meta_accounts=accounts)
    _parties.clear()


@st.cache_data(ttl=3600, max_entries=8, show_spinner="Loading saved file…")
def _read(party_id: str, file_id: int, filename: str) -> tuple[pd.DataFrame, str, str]:
    payload = store().read_file(party_id, file_id)
    try:
        frame, note = PNL.read_any(payload, filename)
        return frame, note, ""
    except Exception as exc:                                    # noqa: BLE001
        return pd.DataFrame(), "", str(exc)


def load_slot(box, user: dict, party: dict, slot: str, label: str,
              headers: str) -> tuple[pd.DataFrame, str, str, str, str]:
    """
    One file slot: save a new upload for everyone, then load the chosen version.

    Returns (frame, cache key, label, note, error). Every widget key carries the
    party id, so an upload can never follow the user to another party.
    """
    pid = party["id"]
    uploaded = box.file_uploader(
        label, type=["csv", "xlsx", "xls", "txt", "tsv"], key=f"upload_{pid}_{slot}",
        help=f"Expected headers — {headers}. Saved for every user; older "
             "uploads are kept.")
    if uploaded is not None:
        token = f"_saved_{pid}_{slot}_{uploaded.file_id}"
        if token not in st.session_state:
            payload = uploaded.getvalue()
            try:
                frame, note = PNL.read_any(payload, uploaded.name)
            except Exception as exc:                            # noqa: BLE001
                return pd.DataFrame(), f"bad::{token}", uploaded.name, "", str(exc)
            try:
                store().save_file(pid, slot, uploaded.name, payload, user["username"])
            except cs.StoreError as exc:
                st.sidebar.error(f"**{label} was NOT saved.** {exc} It is shown "
                                 "for this session only.")
                return frame, f"unsaved::{token}", f"not saved · {uploaded.name}", note, ""
            st.session_state[token] = True
            st.session_state.pop(f"version_{pid}_{slot}", None)
            _files.clear()
            box.success(f"{uploaded.name} saved.")
    try:
        versions = {f["id"]: f for f in _files(pid) if f["slot"] == slot}
        if not versions:
            return pd.DataFrame(), f"none::{pid}::{slot}", "nothing uploaded yet", "", ""

        def describe(i: int) -> str:
            f = versions[i]
            when = pd.Timestamp(f["uploaded_at"]).tz_convert("Asia/Kolkata")
            return f"{when:%d %b %Y %H:%M} · {f['filename']} · {f['uploaded_by']}"

        file_id = next(iter(versions))
        if len(versions) > 1:
            file_id = box.selectbox(f"{label}: which upload", list(versions),
                                    format_func=describe, key=f"version_{pid}_{slot}")
        frame, note, error = _read(pid, file_id, versions[file_id]["filename"])
        return frame, f"cloud::{file_id}", describe(file_id), note, error
    except cs.StoreError as exc:
        return pd.DataFrame(), f"error::{pid}::{slot}", "", "", str(exc)
