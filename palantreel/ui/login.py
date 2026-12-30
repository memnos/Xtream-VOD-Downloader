"""Optional password in front of the web UI, with the sign-in remembered by the browser."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time

import streamlit as st

from palantreel.core import load_app_settings, update_app_settings
from palantreel.i18n import t

COOKIE = "palantreel_session"
REMEMBER_SECONDS = 30 * 24 * 3600
MIN_LENGTH = 8


def _hash(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def managed_by_env() -> bool:
    return bool(os.environ.get("UI_PASSWORD"))


def password_enabled() -> bool:
    return managed_by_env() or bool(load_app_settings().get("password"))


def set_password(password: str) -> None:
    """Store only a salted hash. An empty password switches the login off."""
    if not password:
        update_app_settings(password="")
        return
    salt = secrets.token_hex(16)
    update_app_settings(password=f"{salt}${_hash(password, salt)}")


def check_password(given: str) -> bool:
    env = os.environ.get("UI_PASSWORD")
    if env:
        return hmac.compare_digest(given.encode(), env.encode())
    salt, _, stored = str(load_app_settings().get("password") or "").partition("$")
    return bool(stored) and hmac.compare_digest(_hash(given, salt), stored)


def _signature(expires: str) -> str:
    settings = load_app_settings()
    secret = str(settings.get("session_secret") or "")
    if not secret:
        secret = secrets.token_hex(32)
        update_app_settings(session_secret=secret)
    # The password takes part, so changing it signs every browser out.
    password = os.environ.get("UI_PASSWORD") or str(settings.get("password") or "")
    return hmac.new(secret.encode(), f"{expires}|{password}".encode(), hashlib.sha256).hexdigest()


def session_token(now: float | None = None) -> str:
    expires = str(int((now or time.time()) + REMEMBER_SECONDS))
    return f"{expires}.{_signature(expires)}"


def token_valid(token: str) -> bool:
    expires, _, signature = str(token or "").partition(".")
    if not expires.isdigit() or int(expires) < time.time():
        return False
    return hmac.compare_digest(signature, _signature(expires))


def _write_cookie(value: str, max_age: int) -> None:
    cookie = json.dumps(f"{COOKIE}={value}; path=/; max-age={max_age}; SameSite=Strict")
    st.html(f"<script>document.cookie = {cookie};</script>", unsafe_allow_javascript=True)


def sign_in(remember: bool = True) -> None:
    st.session_state["_signed_in"] = True
    st.session_state.pop("_signed_out", None)
    if remember:
        st.session_state["_cookie"] = (session_token(), REMEMBER_SECONDS)


def sign_out() -> None:
    st.session_state["_signed_in"] = False
    st.session_state["_signed_out"] = True
    st.session_state["_cookie"] = ("", 0)


def require_login() -> None:
    """Stop the page until the password is given. Does nothing when there is no password."""
    pending = st.session_state.pop("_cookie", None)
    if pending:
        _write_cookie(*pending)
    if not password_enabled() or st.session_state.get("_signed_in"):
        return
    if not st.session_state.get("_signed_out") and token_valid(st.context.cookies.get(COOKIE, "")):
        st.session_state["_signed_in"] = True
        return
    # An empty navigation takes away the menu left over from before signing out.
    st.navigation([st.Page(lambda: None, title=t("page_title"), url_path="login")], position="hidden")
    with st.container(horizontal_alignment="center"), st.form("login", width=420):
        given = st.text_input(t("login_password"), type="password")
        remember = st.checkbox(t("login_remember"), value=True)
        submitted = st.form_submit_button(t("login_submit"), type="primary")
    if submitted:
        if check_password(given):
            sign_in(remember)
            st.rerun()
        time.sleep(1)  # slows down guessing
        st.error(t("login_wrong"))
    st.stop()


def password_error(password: str, repeated: str) -> str:
    """Translation key of the problem, or an empty string."""
    if len(password) < MIN_LENGTH:
        return "password_too_short"
    return "" if password == repeated else "password_mismatch"


def render_password_settings() -> None:
    st.subheader(t("password_title"))
    st.caption(t("password_help"))
    if managed_by_env():
        st.info(t("password_env"))
    else:
        active = password_enabled()
        with st.form("password_form", clear_on_submit=True, width=420):
            current = st.text_input(t("password_current"), type="password") if active else ""
            new = st.text_input(t("password_new"), type="password", help=t("password_rule"))
            repeated = st.text_input(t("password_repeat"), type="password")
            save = st.form_submit_button(t("btn_save_plain"), type="primary")
            remove = active and st.form_submit_button(t("password_remove"))
        if (save or remove) and active and not check_password(current):
            time.sleep(1)
            st.error(t("login_wrong"))
        elif remove:
            set_password("")
            st.success(t("password_removed"))
        elif save:
            problem = password_error(new, repeated)
            if problem:
                st.error(t(problem))
            else:
                set_password(new)
                sign_in()
                st.rerun()
    if password_enabled() and st.button(t("sign_out"), icon=":material/logout:"):
        sign_out()
        st.rerun()
