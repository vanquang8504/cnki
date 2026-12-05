"""Parse trang chi tiết bài CNKI (kcms2/article/abstract)."""

from __future__ import annotations

import re
from typing import Any
from bs4 import BeautifulSoup

from app.services.cnki_parse import build_stable_article_url, clean_text

ABSTRACT_PREFIX_RE = re.compile(r"^<正>\s*")

# Re-export for callers that imported from this module
__all__ = ["build_stable_article_url", "parse_detail_page"]


def _join_span_texts(parent) -> str:
    if parent is None:
        return ""
    parts: list[str] = []
    for span in parent.select("span"):
        text = clean_text(span.get_text(" ", strip=True))
        if text:
            parts.append(text)
    return ";".join(parts)


def _parse_abstract(soup: BeautifulSoup) -> str:
    # Ưu tiên hidden input (đủ text, không bị cắt More/Reset)
    hidden = soup.select_one("#abstract_text")
    if hidden is not None:
        value = clean_text(hidden.get("value") or "")
        if value:
            return ABSTRACT_PREFIX_RE.sub("", value)

    summary = soup.select_one("#ChDivSummary") or soup.select_one(
        "span.abstract-text, .abstract-one"
    )
    if summary is not None:
        return ABSTRACT_PREFIX_RE.sub(
            "",
            clean_text(summary.get_text(" ", strip=True)),
        )
    return ""


def _hidden_value(soup: BeautifulSoup, element_id: str) -> str:
    el = soup.select_one(f"#{element_id}")
    if el is None:
        return ""
    return clean_text(el.get("value") or "")


def parse_detail_page(html: str) -> dict[str, Any]:
    """
    Lấy field từ HTML abstract (nội dung gốc server trả về).

    Lưu ý: UI EN của Oversea có thể **MT trên browser** (badge MT /
    View Original). HTML GET trực tiếp vẫn là bản gốc (thường tiếng Trung)
    nếu bài không có abstract/title tiếng Anh sẵn.
    """
    soup = BeautifulSoup(html or "", "lxml")

    title_el = soup.select_one("p.title-one")
    if title_el is None:
        title_el = soup.select_one(".wx-tit h1")
    title = clean_text(title_el.get_text(" ", strip=True)) if title_el else ""

    author = _join_span_texts(soup.select_one("#authorpart"))

    affiliation_parts: list[str] = []
    for h3 in soup.select(".wx-tit h3.author, h3.author"):
        if (h3.get("id") or "").strip().lower() == "authorpart":
            continue
        for span in h3.find_all("span", recursive=False):
            text = clean_text(span.get_text(" ", strip=True))
            if text:
                affiliation_parts.append(text)
    if not affiliation_parts:
        for h3 in soup.select("h3.author"):
            if (h3.get("id") or "").strip().lower() == "authorpart":
                continue
            joined = _join_span_texts(h3)
            if joined:
                affiliation_parts.extend(joined.split(";"))
    affiliation = ";".join(dict.fromkeys(affiliation_parts))

    keyword_parts: list[str] = []
    for link in soup.select("p.keywords a, .keywords a, .keyowrds-one a"):
        text = clean_text(link.get_text(" ", strip=True)).rstrip(";").strip()
        if text:
            keyword_parts.append(text)
    keywords = ";".join(keyword_parts)

    abstract = _parse_abstract(soup)
    cnki_filename = _hidden_value(soup, "param-filename")
    dbcode = _hidden_value(soup, "paramdbcode")

    return {
        "title": title,
        "author": author,
        "affiliation": affiliation,
        "keywords": keywords,
        "abstract": abstract,
        "cnki_filename": cnki_filename,
        "dbcode": dbcode,
        "ok": bool(title or author or keywords or abstract),
    }
