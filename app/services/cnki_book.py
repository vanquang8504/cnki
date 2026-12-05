"""Fetch metadata sách CNKI Oversea qua API hydsi (không parse HTML 404)."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

logger = logging.getLogger(__name__)

# Oversea EN book platform (đúng path browser redirect từ kcms2)
BOOK_SYSID = "225"
BOOK_RESID = "6"
BOOK_HY_CLIENT_ID = "d8e1d9ae063444b6"
BOOK_INFO_URL = (
    "https://book.oversea.cnki.net/hydsi/cbo/relations/v1/publication/"
    f"info/{BOOK_SYSID}/{BOOK_RESID}"
)

OB_PYKM_RE = re.compile(r"^OB\d+", re.I)


def is_book_resource(resource_type: str) -> bool:
    text = (resource_type or "").strip().lower()
    return text in ("books", "book", "图书", "電子書", "电子书")


def pykm_from_url(url: str) -> str:
    if not url or "pykm=" not in url.lower():
        return ""
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:  # noqa: BLE001
        return ""
    return (qs.get("pykm") or qs.get("PYKM") or [""])[0].strip()


def resolve_book_pykm(
    session: requests.Session,
    *,
    url: str,
    cnki_filename: str = "",
) -> str:
    """
    Lấy pykm (OB…) từ filename đã biết, hoặc follow redirect kcms2 → pubdetail.
    """
    fn = (cnki_filename or "").strip()
    if OB_PYKM_RE.match(fn):
        return fn

    known = pykm_from_url(url)
    if known:
        return known

    if not url:
        return ""

    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": "https://oversea.cnki.net/",
    }
    try:
        resp = session.get(
            url,
            headers=headers,
            timeout=60,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        logger.warning("Book resolve pykm failed url=%s err=%s", url, exc)
        return ""

    final = str(resp.url or "")
    pykm = pykm_from_url(final) or pykm_from_url(url)
    if pykm:
        return pykm

    # Một số response 404 vẫn có Location / body chứa pykm=
    loc = resp.headers.get("Location") or ""
    pykm = pykm_from_url(loc)
    if pykm:
        return pykm

    m = re.search(r"pykm=([A-Za-z0-9]+)", resp.text or "", flags=re.I)
    if m:
        return m.group(1).strip()
    return ""


def fetch_book_publication_info(
    session: requests.Session,
    pykm: str,
) -> dict[str, Any]:
    """
    POST hydsi publication/info — nguồn metadata thật của trang sách Oversea.
    """
    pykm = (pykm or "").strip()
    if not pykm:
        return {
            "ok": False,
            "empty_body": True,
            "status": "no_pykm",
            "captcha": False,
        }

    referer = (
        f"https://book.oversea.cnki.net/en/pubdetail?"
        f"sysid={BOOK_SYSID}&resid={BOOK_RESID}&pykm={pykm}"
    )
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://book.oversea.cnki.net",
        "Referer": referer,
        "hy_client_id": BOOK_HY_CLIENT_ID,
        "Content-Length": "0",
    }
    try:
        resp = session.post(
            BOOK_INFO_URL,
            params={"pykm": pykm, "mark": ""},
            data=b"",
            headers=headers,
            timeout=60,
        )
    except requests.RequestException as exc:
        logger.warning("Book API request error pykm=%s err=%s", pykm, exc)
        return {
            "ok": False,
            "empty_body": True,
            "status": "request_error",
            "captcha": False,
            "error": str(exc),
        }

    if resp.status_code == 404:
        return {
            "ok": False,
            "empty_body": True,
            "status": "http_404",
            "captcha": False,
            "pykm": pykm,
        }
    try:
        resp.raise_for_status()
    except requests.HTTPError:
        return {
            "ok": False,
            "empty_body": True,
            "status": f"http_{resp.status_code}",
            "captcha": False,
            "pykm": pykm,
        }

    try:
        payload = resp.json()
    except ValueError:
        return {
            "ok": False,
            "empty_body": True,
            "status": "bad_json",
            "captcha": False,
            "pykm": pykm,
        }

    code = str(payload.get("code") or "")
    data_list = payload.get("dataList") or []
    if code not in ("200", "0") or not isinstance(data_list, list) or not data_list:
        return {
            "ok": False,
            "empty_body": True,
            "status": "not_found",
            "captcha": False,
            "pykm": pykm,
            "msg": payload.get("msg") or payload.get("enmsg"),
        }

    row = data_list[0] if isinstance(data_list[0], dict) else {}
    return parse_book_info_row(row, pykm=pykm)


def parse_book_info_row(row: dict[str, Any], *, pykm: str = "") -> dict[str, Any]:
    title = str(row.get("title") or row.get("source_name") or "").strip()
    author = str(row.get("author") or "").strip()
    abstract = str(row.get("abstract") or "").strip()
    publisher = str(row.get("publisher") or "").strip()
    isbn = str(row.get("isbn") or "").strip()
    catalog = str(row.get("catalog") or "").strip()
    book_id = str(
        row.get("book") or row.get("source_code") or pykm or ""
    ).strip()
    dbcode = str(
        row.get("resourceCode")
        or row.get("productResourceCode")
        or row.get("tablename_field")
        or "BOOK"
    ).strip()
    filename = str(row.get("filename") or book_id).strip()

    # Sách API không có keywords thật — không nhét ISBN/zt_code vào field này
    ok = bool(title or author or abstract)
    return {
        "title": title,
        "author": author,
        "affiliation": publisher,
        "keywords": "",
        "abstract": abstract,
        "catalog": catalog,
        "cnki_filename": book_id or filename,
        "dbcode": dbcode,
        "isbn": isbn,
        "publisher": publisher,
        "pykm": book_id or pykm,
        "ok": ok,
        "empty_body": not ok,
        "status": "ok" if ok else "not_found",
        "captcha": False,
        "url": (
            f"https://book.oversea.cnki.net/en/pubdetail?"
            f"sysid={BOOK_SYSID}&resid={BOOK_RESID}&pykm={book_id or pykm}"
            if (book_id or pykm)
            else ""
        ),
    }


def fetch_book_detail(
    session: requests.Session,
    *,
    url: str,
    cnki_filename: str = "",
) -> dict[str, Any]:
    """Resolve pykm rồi gọi publication/info."""
    pykm = resolve_book_pykm(
        session,
        url=url,
        cnki_filename=cnki_filename,
    )
    if not pykm:
        return {
            "ok": False,
            "empty_body": True,
            "status": "no_pykm",
            "captcha": False,
        }
    return fetch_book_publication_info(session, pykm)
