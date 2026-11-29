"""Persistent visit totals. Never replace the database total with a local file."""

import logging
import os
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

import requests

_LOG = logging.getLogger(__name__)
_DEFAULT_URL = "https://usobrbklqjwjvxesfbxk.supabase.co"
_VISIT_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="visit-counter")
_VISIT_FUTURES: dict[str, Future] = {}
_VISIT_STARTED_AT: dict[str, float] = {}
_VISIT_FUTURES_LOCK = Lock()
_MAX_PENDING_VISITS = 32
_MAX_RETAINED_VISITS = 4096
_VISIT_RESULT_TTL_SECONDS = 12 * 60 * 60


def _prune_visit_futures(now=None):
    """Keep completed results for their session; evict only stale/capacity entries."""
    now = monotonic() if now is None else now
    for token, future in list(_VISIT_FUTURES.items()):
        started_at = _VISIT_STARTED_AT.get(token, now)
        if future.done() and now - started_at > _VISIT_RESULT_TTL_SECONDS:
            _VISIT_FUTURES.pop(token, None)
            _VISIT_STARTED_AT.pop(token, None)

    while len(_VISIT_FUTURES) >= _MAX_RETAINED_VISITS:
        completed = [
            token for token, future in _VISIT_FUTURES.items() if future.done()
        ]
        if not completed:
            break
        oldest = min(completed, key=lambda token: _VISIT_STARTED_AT.get(token, now))
        _VISIT_FUTURES.pop(oldest, None)
        _VISIT_STARTED_AT.pop(oldest, None)


def _setting(name, default=""):
    value = os.environ.get(name)
    if value:
        return value
    try:
        import streamlit as st
        return st.secrets.get(name, default)
    except Exception:
        return default


def _config():
    url = str(_setting("SUPABASE_URL", _DEFAULT_URL)).rstrip("/")
    key = _setting("SUPABASE_KEY")
    if not key or not url.startswith("https://"):
        return None
    return url, {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }


def _valid_count(value):
    # bool is an int subclass, but is not a valid counter response.
    return value if type(value) is int and value >= 0 else None


def read_visit_counter():
    """Return a confirmed persistent total, or None when it is unavailable."""
    config = _config()
    if config is None:
        _LOG.warning("Visit counter is not configured (SUPABASE_KEY missing or URL invalid)")
        return None
    url, headers = config
    try:
        response = requests.get(
            f"{url}/rest/v1/visit_stats",
            params={"id": "eq.1", "select": "count"},
            headers=headers,
            timeout=(3, 5),
        )
        response.raise_for_status()
        rows = response.json()
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return _valid_count(rows[0].get("count"))
    except requests.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status is not None:
            _LOG.warning("Persistent visit total request failed (HTTP %s)", status)
        else:
            _LOG.warning(
                "Persistent visit total request failed (%s)", type(exc).__name__
            )
    except (ValueError, TypeError):
        _LOG.warning("Persistent visit total returned an invalid response")
    return None


def increment_visit_counter(visit_id=None):
    """Atomically count a session once, including retries after a timeout.

    Streamlit must retain visit_id in session_state until success. Database
    setup: sql/visit_counter.sql. No local-file fallback is allowed here.
    """
    token = str(UUID(str(visit_id))) if visit_id is not None else str(uuid4())
    config = _config()
    if config is None:
        _LOG.warning("Visit counter is not configured (SUPABASE_KEY missing or URL invalid)")
        return None
    url, headers = config
    try:
        response = requests.post(
            f"{url}/rest/v1/rpc/register_visit",
            headers=headers,
            json={"p_visit_id": token},
            timeout=(3, 5),
        )
        response.raise_for_status()
        return _valid_count(response.json())
    except requests.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status is not None:
            _LOG.warning("Visit registration failed (HTTP %s)", status)
        else:
            _LOG.warning("Visit registration failed (%s)", type(exc).__name__)
        return None
    except (ValueError, TypeError):
        _LOG.warning("Visit registration returned an invalid response")
        return None


def start_visit_counter_async(visit_id):
    """Schedule a best-effort visit update without blocking a Streamlit rerun."""
    try:
        token = str(UUID(str(visit_id)))
    except (ValueError, TypeError, AttributeError):
        return False

    with _VISIT_FUTURES_LOCK:
        _prune_visit_futures()
        if token in _VISIT_FUTURES:
            return True
        pending_count = sum(not future.done() for future in _VISIT_FUTURES.values())
        if pending_count >= _MAX_PENDING_VISITS:
            return False
        if len(_VISIT_FUTURES) >= _MAX_RETAINED_VISITS:
            return False
        _VISIT_FUTURES[token] = _VISIT_EXECUTOR.submit(increment_visit_counter, token)
        _VISIT_STARTED_AT[token] = monotonic()
    return True


def has_visit_counter_job(visit_id):
    """Whether this process still holds the result for a session's counter job."""
    try:
        token = str(UUID(str(visit_id)))
    except (ValueError, TypeError, AttributeError):
        return False
    with _VISIT_FUTURES_LOCK:
        _prune_visit_futures()
        return token in _VISIT_FUTURES


def poll_visit_counter(visit_id):
    """Return (done, count); never wait for the background request."""
    try:
        token = str(UUID(str(visit_id)))
    except (ValueError, TypeError, AttributeError):
        return True, None

    with _VISIT_FUTURES_LOCK:
        future = _VISIT_FUTURES.get(token)
        if future is None:
            return True, None
        if not future.done():
            return False, None
        _VISIT_FUTURES.pop(token, None)
        _VISIT_STARTED_AT.pop(token, None)

    try:
        return True, _valid_count(future.result())
    except Exception:
        _LOG.warning("Background visit counter result unavailable")
        return True, None
