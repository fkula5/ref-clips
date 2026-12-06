"""Switching the digest off from an e-mail: no login, session or CSRF. The token in the URL is the proof,
so a mail scanner that only GETs the link must not unsubscribe anybody: GET reports the state and POST (the
page's button, or a mail client's one-click `List-Unsubscribe-Post`) does it. Privacy headers come from
`app.privacy`.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import EmailPreference

router = APIRouter()

TOKEN_FORMAT = re.compile(r"^[A-Za-z0-9_-]{43}$")  # security.new_token(); other shapes never reach the DB


def _preference(db: Session, token: str) -> EmailPreference | None:
    if not TOKEN_FORMAT.match(token):
        return None
    return db.scalar(select(EmailPreference).where(EmailPreference.unsubscribe_token == token))


def _page(status_code: int, state: str):
    return JSONResponse({"state": state}, status_code=status_code)


@router.api_route("/unsubscribe/{token}", methods=["GET", "HEAD"])
def unsubscribe_page(token: str, db: Session = Depends(get_db)):
    pref = _preference(db, token)
    if pref is None:
        return _page(404, "invalid")
    return _page(200, "confirm" if pref.digest_enabled else "done")


@router.post("/unsubscribe/{token}")
def unsubscribe(token: str, db: Session = Depends(get_db)):
    pref = _preference(db, token)
    if pref is None:
        return _page(404, "invalid")
    if pref.digest_enabled:
        pref.digest_enabled = False
        db.commit()
    return _page(200, "done")
