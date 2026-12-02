"""Shared FastAPI dependencies and request helpers."""
from __future__ import annotations

import contextlib

from fastapi import HTTPException, Request

from .. import db


def con():
    return db.connect()


@contextlib.contextmanager
def managed_con():
    c = con()
    try:
        yield c
    finally:
        c.close()


def resolve_session_id(c, session_id: str) -> str:
    rows = c.execute(
        "SELECT id FROM sessions WHERE id >= ? AND id < ? LIMIT 2",
        db.prefix_range(session_id),
    ).fetchall()
    if len(rows) != 1:
        raise HTTPException(404 if not rows else 409, "no such session" if not rows else "ambiguous session prefix")
    return rows[0]["id"]


def etag_matches(request: Request, etag: str) -> bool:
    inm = request.headers.get("if-none-match")
    if not inm:
        return False
    return any(tok.strip().removeprefix("W/") == etag for tok in inm.split(","))
