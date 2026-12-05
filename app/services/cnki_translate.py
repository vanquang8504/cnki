"""Dịch text qua API MT của CNKI Oversea (cùng endpoint browser dùng)."""

from __future__ import annotations

import logging
import re
from typing import Any

import requests

from app.services.cnki_parse import clean_text

logger = logging.getLogger(__name__)

# Browser (nxgpdata-request.js → translate()):
#   POST https://t.oversea.cnki.net/wanproxy/maas/v1/content
#   body: {"type":0,"query":[{"id":"TI","words":"..."}]}
TRANSLATE_URL = "https://t.oversea.cnki.net/wanproxy/maas/v1/content"
CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# id chỉ để logging/tương thích browser; server vẫn dịch theo words
FIELD_IDS = {
    "title": "TI",
    "keywords": "KY",
    "abstract": "AB",
}


def _needs_translate(text: str) -> bool:
    return bool(text and CJK_RE.search(text))


class CnkiTranslator:
    """Gọi maas content API với cookie session Oversea (withCredentials)."""

    def __init__(self, session: requests.Session) -> None:
        self.session = session

    def translate_text(self, text: str, *, field_id: str = "TI") -> str:
        text = clean_text(text)
        if not text or not _needs_translate(text):
            return text

        payload = {
            "type": 0,
            "query": [{"id": field_id, "words": text}],
        }
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/json",
            "Origin": "https://oversea.cnki.net",
            "Referer": "https://oversea.cnki.net/",
            "X-Requested-With": "XMLHttpRequest",
        }
        resp = self.session.post(
            TRANSLATE_URL,
            json=payload,
            headers=headers,
            timeout=60,
        )
        resp.raise_for_status()
        body = resp.json()
        try:
            words = body["data"]["query"][0]["words"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"CNKI Oversea MT empty: {body!r}") from exc
        return clean_text(str(words))


def translate_article_fields(
    fields: dict[str, Any],
    translator: CnkiTranslator,
) -> dict[str, Any]:
    """
    Dịch title / keywords / abstract nếu còn chữ Hán.
    Trả thêm ``translated`` (bool).
    """
    updates: dict[str, Any] = {"translated": False}
    changed = False

    for key in ("title", "keywords", "abstract"):
        value = fields.get(key) or ""
        if not _needs_translate(value):
            continue
        try:
            translated = translator.translate_text(
                value,
                field_id=FIELD_IDS.get(key, "TI"),
            )
        except Exception as exc:  # noqa: BLE001 — giữ bản gốc nếu API fail
            logger.warning("Oversea MT failed field=%s err=%s", key, exc)
            updates["translated"] = False
            return updates
        if translated and translated != value:
            updates[key] = translated
            changed = True

    updates["translated"] = changed
    return updates
