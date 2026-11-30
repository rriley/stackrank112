"""Shared-passcode-per-role authentication."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
from typing import Callable

from fastapi import HTTPException, Request

log = logging.getLogger("stackrank")

ROLES = ("A", "B", "admin")
ROLE_LABELS = {"A": "Team A", "B": "Team B", "admin": "Admin"}
ENV_VARS = {"A": "STACKRANK_PASSCODE_A", "B": "STACKRANK_PASSCODE_B", "admin": "STACKRANK_PASSCODE_ADMIN"}


def load_passcodes() -> dict[str, str]:
    codes: dict[str, str] = {}
    for role, var in ENV_VARS.items():
        val = os.environ.get(var, "").strip()
        if not val:
            val = secrets.token_urlsafe(9)
            print(f"[stackrank] {var} not set; generated passcode for {ROLE_LABELS[role]}: {val}", flush=True)
        codes[role] = val
    if len(set(codes.values())) != len(codes):
        raise RuntimeError("Each role must have a distinct passcode")
    return codes


def match_passcode(passcodes: dict[str, str], attempt: str) -> str | None:
    """Constant-time check against every role (no early exit)."""
    found = None
    for role, code in passcodes.items():
        if hmac.compare_digest(code.encode(), attempt.encode()):
            found = role
    return found


class LoginRequired(Exception):
    pass


def current_role(request: Request) -> str | None:
    role = request.session.get("role")
    return role if role in ROLES else None


def page_role(*allowed: str) -> Callable[[Request], str]:
    """Dependency for HTML pages: redirects to /login when not allowed."""

    def dep(request: Request) -> str:
        role = current_role(request)
        if role not in allowed:
            raise LoginRequired()
        return role  # type: ignore[return-value]

    return dep


def api_role(*allowed: str) -> Callable[[Request], str]:
    """Dependency for JSON/form endpoints: 401/403 when not allowed."""

    def dep(request: Request) -> str:
        role = current_role(request)
        if role is None:
            raise HTTPException(401, "Not logged in")
        if role not in allowed:
            raise HTTPException(403, "Not permitted for this role")
        return role

    return dep
