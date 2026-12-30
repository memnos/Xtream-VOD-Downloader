"""One small request per service, to tell the first-run setup whether a value works."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import requests

from palantreel.core import XTREAM_HTTP_USER_AGENT


def normalize_url(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    return value if not value or "://" in value else f"http://{value}"


def check_provider(host: str, user: str, password: str) -> str:
    """'ok', 'refused' or 'unreachable'.

    A single request, outside provider_gate: a typo here must not start the
    pause that protects a working account.
    """
    try:
        response = requests.get(
            f"{normalize_url(host)}/player_api.php",
            params={"username": user, "password": password},
            headers={"User-Agent": XTREAM_HTTP_USER_AGENT, "Connection": "close"},
            timeout=(10, 20),
        )
        if response.status_code in (401, 403):
            return "refused"
        response.raise_for_status()
        info = response.json().get("user_info") or {}
    except (requests.RequestException, ValueError, AttributeError):
        return "unreachable"
    return "ok" if str(info.get("auth")).lower() in {"1", "true"} else "refused"


def check_tmdb(api_key: str) -> str:
    try:
        response = requests.get(
            "https://api.themoviedb.org/3/configuration", params={"api_key": api_key}, timeout=10
        )
    except requests.RequestException:
        return "unreachable"
    if response.status_code == 401:
        return "refused"
    return "ok" if response.ok else "unreachable"


def check_proxy(host: str, port: int) -> str:
    try:
        response = requests.get(f"http://{host}:{port}/health", timeout=4)
    except (requests.RequestException, ValueError):
        return "unreachable"
    return "ok" if response.ok and response.text.strip() == "ok" else "unreachable"


def suggest_proxy_host(browser_host: str) -> str:
    """The address the browser used, or this computer's network address."""
    try:
        name = urlsplit(f"//{browser_host or ''}").hostname or ""
    except ValueError:
        name = ""
    if name and name != "localhost" and not name.startswith("127.") and name != "::1":
        return name
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # sends nothing, only picks a network card
            address = probe.getsockname()[0]
    except OSError:
        return ""
    # 172.16-31 is what Docker gives to a container: players cannot reach it.
    if ipaddress.ip_address(address) in ipaddress.ip_network("172.16.0.0/12"):
        return ""
    return address
