"""Optional password in front of the web UI, switched on with UI_PASSWORD."""
from __future__ import annotations

import hmac
import os
import time

import streamlit as st

from i18n import t


def require_login() -> None:
    """Stop the page until the password is given. Does nothing when UI_PASSWORD is empty."""
    expected = os.environ.get("UI_PASSWORD", "")
    if not expected or st.session_state.get("_signed_in"):
        return
    with st.form("login"):
        given = st.text_input(t("login_password"), type="password")
        submitted = st.form_submit_button(t("login_submit"), type="primary")
    if submitted:
        if hmac.compare_digest(given.encode(), expected.encode()):
            st.session_state["_signed_in"] = True
            st.rerun()
        time.sleep(1)  # slows down guessing
        st.error(t("login_wrong"))
    st.stop()
