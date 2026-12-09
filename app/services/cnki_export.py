"""Grid lấy export_id (cbItem) → POST /dm8/api/ShowExport (NoteExpress)."""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

from app.schemas.search import (
    ArticleItem,
    ExportRequest,
    ExportResponse,
    KeywordStats,
)
from app.services.cnki_crawl import (
    _decode_html,
    _fetch_article_detail,
    _fetch_page_with_retries,
    _make_session,
    _sleep_grid_delay,
)
from app.services.cnki_parse import (
    is_saveable_pub_date,
    normalize_pub_date,
    prefer_article_url,
    pub_year,
)
from app.services.cnki_query import normalize_search_field
from app.services.txt_export import (
    build_keyword_stats,
    keyword_output_dir,
    save_one_article_txt,
    write_master_summary_txt,
    write_summary_txt,
)

logger = logging.getLogger(__name__)

SHOW_EXPORT_URL = "https://oversea.cnki.net/dm8/api/ShowExport"
EXPORT_PAGE_SIZE_DEFAULT = 50
EXPORT_DELAY_MIN = 0.8
EXPORT_DELAY_MAX = 1.6
# Số PageIndex tối đa cho 1 chunk ShowExport (thường 1–2 trang là đủ)
EXPORT_MAX_PAGES_PER_CHUNK = 5
# ShowExport trả shell rỗng (~hidMode) khi hết trang / lỗi
REF_MARKERS = ("{Reference Type}", "{参考类型}")


def _sleep_export_delay() -> None:
    time.sleep(random.uniform(EXPORT_DELAY_MIN, EXPORT_DELAY_MAX))


# Export miss → detail. CNKI rate-limit detail ~5 request / 60s (cửa sổ trượt):
# vượt quá → HTTP 200 nhưng trang 「未找到相关数据」 (status not_found).
# Nghỉ giữa 2 dòng miss (sau khi xong 1 dòng, trước dòng kế)
EXPORT_MISS_ROW_DELAY_MIN = 12.0
EXPORT_MISS_ROW_DELAY_MAX = 15.0
# Nghỉ giữa các lần thử cùng 1 dòng (URL ổn định → href gốc → href gốc)
EXPORT_MISS_RETRY_DELAY_MIN = 28.0
EXPORT_MISS_RETRY_DELAY_MAX = 32.0
# Số lần gọi href gốc trên grid (kcms2?v=…) khi URL ổn định lỗi
EXPORT_MISS_RAW_TRIES = 2


def _sleep_export_miss_row_delay() -> None:
    time.sleep(random.uniform(EXPORT_MISS_ROW_DELAY_MIN, EXPORT_MISS_ROW_DELAY_MAX))


def _sleep_export_miss_retry_delay() -> None:
    time.sleep(
        random.uniform(EXPORT_MISS_RETRY_DELAY_MIN, EXPORT_MISS_RETRY_DELAY_MAX)
    )


def _field_map_from_noteexpress_block(text: str) -> dict[str, str]:
    """Parse một khối NoteExpress ``{Key}: value``."""
    fields: dict[str, str] = {}
    # Tách theo {Key}:
    parts = re.split(r"\{([^}]+)\}\s*:\s*", text)
    # parts[0] preamble, rồi key, value, key, value...
    i = 1
    while i + 1 < len(parts):
        key = parts[i].strip()
        value = parts[i + 1]
        # value chạy đến trước key kế (đã split) — trim HTML/nbsp
        value = BeautifulSoup(value, "lxml").get_text(" ", strip=True)
        value = re.sub(r"\s+", " ", value).strip()
        if key:
            fields[key] = value
        i += 2
    return fields


def parse_show_export_html(html: str) -> list[ArticleItem]:
    """Parse HTML ShowExport (NoteExpress list) → ArticleItem."""
    if not html or not any(m in html for m in REF_MARKERS):
        return []

    soup = BeautifulSoup(html, "lxml")
    items: list[ArticleItem] = []
    lis = soup.select("ul.literature-list > li")
    if not lis:
        # Fallback: tách theo Reference Type
        chunks = re.split(
            r"(?=\{Reference Type\}|\{参考类型\})",
            html,
        )
        for chunk in chunks:
            if not any(m in chunk for m in REF_MARKERS):
                continue
            fields = _field_map_from_noteexpress_block(
                BeautifulSoup(chunk, "lxml").get_text("\n", strip=False)
            )
            article = _article_from_export_fields(fields)
            if article:
                items.append(article)
        return items

    for li in lis:
        text = li.get_text("\n", strip=False)
        fields = _field_map_from_noteexpress_block(text)
        article = _article_from_export_fields(fields)
        if article:
            items.append(article)
    return items


def _article_from_export_fields(fields: dict[str, str]) -> ArticleItem | None:
    title = fields.get("Title") or fields.get("题名") or ""
    author = fields.get("Author") or fields.get("作者") or ""
    affiliation = (
        fields.get("Author Address")
        or fields.get("机构")
        or fields.get("AuthorAddress")
        or ""
    )
    keywords = fields.get("Keywords") or fields.get("关键词") or ""
    abstract = fields.get("Abstract") or fields.get("摘要") or ""
    url = (
        fields.get("URL")
        or fields.get("Url")
        or fields.get("网址")
        or fields.get("链接")
        or fields.get("Link")
        or ""
    ).strip()
    journal = fields.get("Journal") or fields.get("刊名") or ""
    resource = "Journals" if journal else ""
    if fields.get("Reference Type") or fields.get("参考类型"):
        ref = fields.get("Reference Type") or fields.get("参考类型") or ""
        if "Book" in ref or "书" in ref:
            resource = "Books"
        elif "Thesis" in ref or "Dissertation" in ref or "学位" in ref:
            resource = "Dissertations"
        elif journal:
            resource = "Journals"

    year_raw = fields.get("Year") or fields.get("年") or fields.get("年份") or ""
    pub_date = normalize_pub_date(year_raw)

    if not (title or abstract or url):
        return None

    dbcode = ""
    cnki_filename = ""
    if url:
        try:
            qs = parse_qs(urlparse(url).query)
            dbcode = (qs.get("dbcode") or qs.get("DBCode") or [""])[0]
            cnki_filename = (
                qs.get("filename")
                or qs.get("FileName")
                or qs.get("pykm")
                or qs.get("PYKM")
                or [""]
            )[0]
        except Exception:  # noqa: BLE001
            pass

    # NoteExpress thiếu URL → dựng từ dbcode/filename/pykm nếu có trong URL khác
    url = prefer_article_url(
        url,
        dbcode=dbcode,
        cnki_filename=cnki_filename,
        resource_type=resource,
        language="en",
    )

    return ArticleItem(
        url=url,
        title=title,
        author=author,
        affiliation=affiliation,
        keywords=keywords,
        abstract=abstract,
        dbcode=dbcode,
        cnki_filename=cnki_filename,
        resource_type=resource,
        pub_date=pub_date,
        detail_ok=True,
    )


def collect_grid_rows(
    session: requests.Session,
    *,
    url: str,
    keyword: str,
    language: str,
    page_num: int,
    page_size: int,
    max_pages: int | None,
    field: str | None = None,
) -> tuple[list[ArticleItem], int, str | None]:
    """
    Phân trang grid — **giữ mọi row đúng thứ tự STT** (kể cả trùng export_id).

    Returns: (rows, grid_total, stopped_reason)
    """
    rows: list[ArticleItem] = []
    turnpage = ""
    total = 0
    current = page_num
    pages_fetched = 0
    stopped: str | None = None

    while True:
        if max_pages is not None and pages_fetched >= max_pages:
            stopped = "max_pages"
            break

        page = _fetch_page_with_retries(
            session,
            url,
            keyword,
            language=language,
            page_num=current,
            page_size=page_size,
            turnpage=turnpage,
            field=field,
        )

        if page.get("empty_body"):
            stopped = (
                "rate_limit"
                if pages_fetched > 0
                else "empty_response: cookie/language"
            )
            break
        if page.get("blocked") and not page.get("articles"):
            stopped = "captcha_or_blocked"
            break

        if page.get("total"):
            total = page["total"]

        batch_articles: list[ArticleItem] = page.get("articles") or []
        # Gán STT dự phòng nếu HTML thiếu số seq
        base_stt = (current - 1) * page_size
        for i, art in enumerate(batch_articles):
            if not art.grid_stt:
                batch_articles[i] = art.model_copy(
                    update={"grid_stt": base_stt + i + 1}
                )
        # Không bỏ trùng id — STT khớp web
        rows.extend(batch_articles)

        pages_fetched += 1
        if not batch_articles:
            stopped = "empty_page"
            break

        next_turnpage = page.get("turnpage") or ""
        if not next_turnpage:
            stopped = "completed" if rows else "no_turnpage"
            break
        if total and len(rows) >= total:
            stopped = "completed"
            break

        turnpage = next_turnpage
        current += 1
        _sleep_grid_delay()

    if stopped is None:
        stopped = "completed"
    return rows, total, stopped


def _unique_export_ids(rows: list[ArticleItem]) -> list[str]:
    """Id lần đầu xuất hiện — chỉ để gọi ShowExport (fetch nội dung)."""
    ids: list[str] = []
    seen: set[str] = set()
    for row in rows:
        eid = (row.export_id or "").strip()
        if not eid or eid in seen:
            continue
        seen.add(eid)
        ids.append(eid)
    return ids


def _norm_title(text: str) -> str:
    """Chuẩn hóa title để khớp grid ↔ NoteExpress (bỏ 知网/版权 / punct / space)."""
    t = (text or "").strip().lower()
    t = t.replace("知网", "").replace("版权", "")
    t = re.sub(r"[《》〈〉<>\[\]【】]", "", t)
    t = re.sub(r"[:：\-_—,，.。;；|/\\·•]+", "", t)
    t = re.sub(r"\s+", "", t)
    return t


def _norm_author(text: str) -> str:
    t = (text or "").strip().lower()
    t = t.replace("著", "")
    t = re.sub(r"[;；,，、/\s]+", "", t)
    return t


def _article_key(article: ArticleItem) -> str:
    db = (article.dbcode or "").strip().upper()
    fn = (article.cnki_filename or "").strip()
    if db and fn:
        return f"{db}:{fn}"
    if fn:
        return fn
    return ""


def _authors_compatible(a: str, b: str) -> bool:
    na, nb = _norm_author(a), _norm_author(b)
    if not na or not nb:
        return False
    return na == nb or na in nb or nb in na


def match_export_content(
    rows: list[ArticleItem],
    exported: list[ArticleItem],
) -> list[ArticleItem | None]:
    """
    Gán nội dung ShowExport cho từng dòng grid (đúng STT).

    Thứ tự: ``dbcode:filename`` → title + năm + author → title + năm →
    title + author → title (consume từng bản export, tránh miss khi trùng
    「约稿启事」).
    """
    pool = list(exported)
    by_key: dict[str, int] = {}
    by_title: dict[str, list[int]] = {}
    for j, art in enumerate(pool):
        key = _article_key(art)
        if key and key not in by_key:
            by_key[key] = j
        nt = _norm_title(art.title)
        if nt:
            by_title.setdefault(nt, []).append(j)

    used: set[int] = set()
    matched: list[ArticleItem | None] = []

    def _take(j: int) -> ArticleItem | None:
        if j < 0 or j >= len(pool) or j in used:
            return None
        used.add(j)
        return pool[j]

    def _years_compatible(a: ArticleItem, b: ArticleItem) -> bool:
        ya, yb = pub_year(a.pub_date), pub_year(b.pub_date)
        if ya is None or yb is None:
            return False
        return ya == yb

    def _pick_from_indices(indices: list[int], row: ArticleItem) -> ArticleItem | None:
        free = [j for j in indices if j not in used]
        if not free:
            return None
        if len(free) == 1:
            return _take(free[0])

        # 1) author + năm
        for j in free:
            art = pool[j]
            if _authors_compatible(row.author, art.author) and _years_compatible(
                row, art
            ):
                return _take(j)
        # 2) chỉ năm (约稿启事 2020 vs 2017)
        year_hits = [j for j in free if _years_compatible(row, pool[j])]
        if len(year_hits) == 1:
            return _take(year_hits[0])
        if len(year_hits) > 1:
            for j in year_hits:
                if _authors_compatible(row.author, pool[j].author):
                    return _take(j)
            # vẫn trùng năm — để detail fallback; chưa consume
            return None
        # 3) chỉ author
        for j in free:
            if _authors_compatible(row.author, pool[j].author):
                return _take(j)
        # 4) title ngắn / không author: lấy bản chưa dùng nếu đủ dài hoặc prefix
        nt = _norm_title(row.title)
        if nt and len(nt) >= 6:
            return _take(free[0])
        return None

    for row in rows:
        hit: ArticleItem | None = None
        key = _article_key(row)
        if key and key in by_key:
            hit = _take(by_key[key])

        if hit is None:
            nt = _norm_title(row.title)
            if nt and nt in by_title:
                hit = _pick_from_indices(by_title[nt], row)

        if hit is None:
            nt = _norm_title(row.title)
            if nt:
                for j, art in enumerate(pool):
                    if j in used:
                        continue
                    et = _norm_title(art.title)
                    if not et:
                        continue
                    if not (nt in et or et in nt or et.startswith(nt) or nt.startswith(et)):
                        continue
                    short = min(len(nt), len(et)) < 6
                    if short and not (
                        _authors_compatible(row.author, art.author)
                        or _years_compatible(row, art)
                    ):
                        continue
                    if _years_compatible(row, art) or not short:
                        hit = _take(j)
                        break
                    if _authors_compatible(row.author, art.author):
                        hit = _take(j)
                        break
        matched.append(hit)

    # Grid có thể liệt kê cùng 1 bài ở 2 STT (cùng dbcode:filename) nhưng
    # ShowExport chỉ trả 1 bản → dòng sau dùng lại nội dung dòng đã khớp,
    # không phải gọi detail.
    by_row_key: dict[str, ArticleItem] = {}
    for row, hit in zip(rows, matched):
        key = _article_key(row)
        if hit is not None and key and key not in by_row_key:
            by_row_key[key] = hit
    for i, (row, hit) in enumerate(zip(rows, matched)):
        if hit is None:
            twin = by_row_key.get(_article_key(row))
            if twin is not None:
                matched[i] = twin
    return matched


def fetch_show_export_page(
    session: requests.Session,
    *,
    export_url: str,
    file_names: list[str],
    page_index: int,
    page_size: int = EXPORT_PAGE_SIZE_DEFAULT,
    display_mode: str = "NoteExpress",
    language: str = "EN",
) -> dict[str, Any]:
    """Một trang ShowExport."""
    if not file_names:
        return {"ok": False, "articles": [], "empty": True, "html_len": 0}

    # Cookie jar đã có; header referer đúng trang export
    headers = {
        "Accept": "text/plain, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded",
        "Origin": "https://oversea.cnki.net",
        "Referer": (
            "https://oversea.cnki.net/dm8/manage/export.html"
            f"?language={language}&uniplatform=OVERSEA"
        ),
        "X-Requested-With": "XMLHttpRequest",
    }
    body = {
        "FileName": ",".join(file_names),
        "DisplayMode": display_mode,
        # Không sort — giảm lệch thứ tự so với FileName (vẫn khớp bằng title/key)
        "OrderParam": "0",
        "OrderType": "asc",
        "SelectField": "",
        "PageIndex": str(page_index),
        "PageSize": str(page_size),
        "language": language,
        "uniplatform": "OVERSEA",
        "subject": "",
        "auc": "",
        "random": str(random.random()),
    }
    resp = session.post(export_url, data=body, headers=headers, timeout=120)
    resp.raise_for_status()
    html = _decode_html(resp)
    articles = parse_show_export_html(html)
    return {
        "ok": True,
        "articles": articles,
        "empty": len(articles) == 0,
        "html_len": len(html),
        "status_code": resp.status_code,
    }


def export_all_pages(
    session: requests.Session,
    *,
    export_url: str,
    file_names: list[str],
    page_size: int = EXPORT_PAGE_SIZE_DEFAULT,
    display_mode: str = "NoteExpress",
    language: str = "en",
) -> tuple[list[ArticleItem], int, str | None]:
    """
    Gọi ShowExport theo **chunk FileName** (≤ page_size id/lần).

    Gửi cả nghìn id một POST làm CNKI trả shell rỗng → ``exported=0``
    (mọi txt báo thiếu dù trên web export vẫn có đủ abstract).
    """
    if not file_names:
        return [], 0, "no_export_ids"

    lang = "EN" if language.lower().startswith("en") else "EN"
    # Số id / request = export_page_size từ body (schema giới hạn 1–50)
    chunk_size = max(1, int(page_size or EXPORT_PAGE_SIZE_DEFAULT))
    articles: list[ArticleItem] = []
    pages = 0
    stopped: str | None = None
    empty_chunks = 0

    total_chunks = (len(file_names) + chunk_size - 1) // chunk_size
    for chunk_i in range(0, len(file_names), chunk_size):
        chunk = file_names[chunk_i : chunk_i + chunk_size]
        chunk_no = chunk_i // chunk_size + 1
        page_index = 1
        chunk_got = 0

        while True:
            logger.info(
                "ShowExport chunk=%s/%s page=%s ids=%s",
                chunk_no,
                total_chunks,
                page_index,
                len(chunk),
            )
            try:
                page = fetch_show_export_page(
                    session,
                    export_url=export_url,
                    file_names=chunk,
                    page_index=page_index,
                    page_size=chunk_size,
                    display_mode=display_mode,
                    language=lang,
                )
            except requests.RequestException as exc:
                stopped = f"request_error: {exc}"
                logger.warning(
                    "ShowExport request error chunk=%s page=%s err=%s",
                    chunk_no,
                    page_index,
                    exc,
                )
                break

            batch: list[ArticleItem] = page["articles"]
            if not batch:
                if chunk_got == 0:
                    empty_chunks += 1
                    logger.warning(
                        "ShowExport empty chunk=%s/%s html_len=%s",
                        chunk_no,
                        total_chunks,
                        page.get("html_len"),
                    )
                break

            articles.extend(batch)
            chunk_got += len(batch)
            pages += 1
            # Không dừng khi len(batch) < chunk_size: CNKI có thể trả 46/47 bài
            # ở PageIndex=1 rồi đẩy bài cuối sang PageIndex=2 (đo chunk 50 id
            # của 本土化: trang 1 = 46, trang 2 = 1 bài STT 1, trang 3 rỗng).
            # → gọi tiếp đến khi trang rỗng; chặn trên để không lặp vô hạn.
            if chunk_got >= len(chunk) or page_index >= EXPORT_MAX_PAGES_PER_CHUNK:
                break
            page_index += 1
            _sleep_export_delay()

        if stopped and stopped.startswith("request_error"):
            break
        _sleep_export_delay()

    if stopped is None:
        if not articles:
            stopped = "export_empty"
        elif empty_chunks:
            stopped = f"completed+empty_chunks={empty_chunks}"
        else:
            stopped = "completed"

    logger.info(
        "ShowExport done articles=%s pages=%s chunks=%s empty_chunks=%s stop=%s",
        len(articles),
        pages,
        total_chunks,
        empty_chunks,
        stopped,
    )
    return articles, pages, stopped


def _enrich_match_rows(
    session: requests.Session,
    payload: ExportRequest,
    rows: list[ArticleItem],
) -> tuple[list[ArticleItem | None], list[ArticleItem], str | None]:
    """
    ShowExport + khớp + detail fallback cho **một batch** (thường = 1 trang grid).

    Returns: (matched, exported, export_stop)
    """
    unique_ids = _unique_export_ids(rows)
    exported: list[ArticleItem] = []
    export_stop: str | None = None
    if unique_ids:
        exported, _pages, export_stop = export_all_pages(
            session,
            export_url=payload.export_url or SHOW_EXPORT_URL,
            file_names=unique_ids,
            page_size=payload.export_page_size,
            display_mode=payload.display_mode,
            language=payload.language,
        )
    else:
        export_stop = "no_export_ids"

    matched = match_export_content(rows, exported)

    for i, (row, content) in enumerate(zip(rows, matched)):
        if content is not None:
            continue
        # 1) URL ổn định (pubdetail sách OB… / detail.aspx dbcode+filename) — 1 lần
        # 2) Lỗi → href gốc trên grid (kcms2?v=…) — tối đa EXPORT_MISS_RAW_TRIES lần
        # Giữa mọi lần gọi nghỉ EXPORT_MISS_RETRY_DELAY_MIN..MAX giây
        raw = (row.grid_url or "").strip()
        main = (row.url or "").strip()
        stable = main if main and main != raw else ""
        candidates: list[str] = []
        if stable:
            candidates.append(stable)
        if raw:
            candidates.extend([raw] * EXPORT_MISS_RAW_TRIES)
        if not candidates:
            continue

        detail: dict = {"ok": False}
        detail_url = candidates[0]
        for attempt, url in enumerate(candidates, start=1):
            if attempt > 1:
                _sleep_export_miss_retry_delay()
            detail_url = url
            logger.info(
                "Export miss → detail STT=%s try=%s/%s url=%s title=%s",
                row.grid_stt,
                attempt,
                len(candidates),
                url,
                (row.title or "")[:40],
            )
            try:
                detail = _fetch_article_detail(
                    session, url, language=payload.language
                )
            except Exception:  # noqa: BLE001
                detail = {"ok": False}
            if detail.get("ok"):
                break
            logger.warning(
                "Export miss detail fail STT=%s url=%s status=%s",
                row.grid_stt,
                url,
                detail.get("status"),
            )
        if detail.get("ok"):
            matched[i] = ArticleItem(
                url=detail.get("final_url") or detail_url,
                title=detail.get("title") or row.title,
                author=detail.get("author") or row.author,
                affiliation=detail.get("affiliation") or "",
                keywords=detail.get("keywords") or "",
                abstract=detail.get("abstract") or "",
                dbcode=detail.get("dbcode") or row.dbcode,
                cnki_filename=detail.get("cnki_filename") or row.cnki_filename,
                resource_type=row.resource_type,
                pub_date=row.pub_date,
                grid_stt=row.grid_stt,
                export_id=row.export_id,
                detail_ok=True,
            )
        _sleep_export_miss_row_delay()

    return matched, exported, export_stop


def _save_matched_rows(
    rows: list[ArticleItem],
    matched: list[ArticleItem | None],
    *,
    filename: str,
    keyword: str,
    language: str,
    from_year: int | None,
) -> tuple[list[ArticleItem], list[int], list[int], int]:
    """
    Ghi txt cho batch đã khớp.

    Returns: (saved, miss_stt, skipped_old, max_stt)
    """
    lang = language or "EN"
    miss_stt = [
        (rows[i].grid_stt or (i + 1))
        for i, m in enumerate(matched)
        if m is None
    ]
    saved: list[ArticleItem] = []
    skipped_old: list[int] = []
    max_stt = 0

    for i, row in enumerate(rows):
        stt = row.grid_stt or (i + 1)
        max_stt = max(max_stt, stt)
        pub = normalize_pub_date(row.pub_date) or (
            normalize_pub_date(matched[i].pub_date) if matched[i] else ""
        )
        if not is_saveable_pub_date(pub or row.pub_date, from_year=from_year):
            skipped_old.append(stt)
            continue

        eid = (row.export_id or "").strip()
        content = matched[i]
        if content is not None:
            dbcode = content.dbcode or row.dbcode
            cnki_filename = content.cnki_filename or row.cnki_filename
            resource_type = content.resource_type or row.resource_type
            url = prefer_article_url(
                content.url,
                row.url,
                dbcode=dbcode,
                cnki_filename=cnki_filename,
                resource_type=resource_type,
                language=lang,
            )
            article = content.model_copy(
                update={
                    "export_id": eid or content.export_id,
                    "detail_ok": True,
                    "title": (
                        content.title
                        if len(content.title or "") >= len(row.title or "")
                        else (row.title or content.title)
                    ),
                    "author": content.author or row.author,
                    "resource_type": resource_type,
                    "dbcode": dbcode,
                    "cnki_filename": cnki_filename,
                    "url": url,
                    "pub_date": pub or content.pub_date or row.pub_date,
                    "grid_stt": stt,
                    "txt_path": "",
                }
            )
        else:
            url = prefer_article_url(
                row.url,
                dbcode=row.dbcode,
                cnki_filename=row.cnki_filename,
                resource_type=row.resource_type,
                language=lang,
            )
            article = row.model_copy(
                update={
                    "detail_ok": True,
                    "url": url,
                    "pub_date": pub or row.pub_date,
                    "grid_stt": stt,
                    "abstract": row.abstract
                    or (
                        "Không lấy được ShowExport cho dòng này "
                        "(thiếu cbItem / không khớp title)."
                    ),
                    "txt_path": "",
                }
            )
        saved.append(
            save_one_article_txt(
                article,
                filename=filename,
                keyword=keyword,
                index=stt,
            )
        )

    return saved, miss_stt, skipped_old, max_stt


def export_keyword(
    session: requests.Session,
    payload: ExportRequest,
    *,
    filename: str,
    keyword: str,
    field: str,
    from_year: int | None = None,
) -> KeywordStats:
    """
    Mỗi trang grid → ShowExport + detail miss → ghi txt ngay → trang kế.

    Không đợi lấy hết lưới rồi mới export.
    """
    field_norm = normalize_search_field(field)
    page_size = payload.pageSize
    max_pages = payload.max_pages
    turnpage = ""
    current = payload.pageNum
    pages_fetched = 0
    grid_total = 0
    grid_stop: str | None = None
    export_stop: str | None = None

    all_saved: list[ArticleItem] = []
    all_miss: list[int] = []
    all_skipped: list[int] = []
    max_stt = 0
    rows_seen = 0

    while True:
        if max_pages is not None and pages_fetched >= max_pages:
            grid_stop = "max_pages"
            break

        page = _fetch_page_with_retries(
            session,
            payload.url,
            keyword,
            language=payload.language,
            page_num=current,
            page_size=page_size,
            turnpage=turnpage,
            field=field,
        )

        if page.get("empty_body"):
            grid_stop = (
                "rate_limit"
                if pages_fetched > 0
                else "empty_response: cookie/language"
            )
            break
        if page.get("blocked") and not page.get("articles"):
            grid_stop = "captcha_or_blocked"
            break

        if page.get("total"):
            grid_total = page["total"]

        batch: list[ArticleItem] = list(page.get("articles") or [])
        base_stt = (current - 1) * page_size
        for i, art in enumerate(batch):
            if not art.grid_stt:
                batch[i] = art.model_copy(
                    update={"grid_stt": base_stt + i + 1}
                )

        pages_fetched += 1
        if not batch:
            grid_stop = "empty_page"
            break

        rows_seen += len(batch)
        logger.info(
            "Export page=%s keyword=%s rows=%s total=%s — export+save now",
            current,
            keyword,
            len(batch),
            grid_total,
        )

        matched, exported, page_export_stop = _enrich_match_rows(
            session, payload, batch
        )
        if page_export_stop and export_stop is None:
            export_stop = page_export_stop
        elif page_export_stop and page_export_stop not in (
            "completed",
            "no_export_ids",
        ):
            export_stop = page_export_stop

        if any(m is None for m in matched):
            logger.warning(
                "Export page miss keyword=%s page=%s miss=%s/%s exported=%s",
                keyword,
                current,
                sum(1 for m in matched if m is None),
                len(batch),
                len(exported),
            )

        saved, miss_stt, skipped, page_max = _save_matched_rows(
            batch,
            matched,
            filename=filename,
            keyword=keyword,
            language=payload.language,
            from_year=from_year,
        )
        all_saved.extend(saved)
        all_miss.extend(miss_stt)
        all_skipped.extend(skipped)
        max_stt = max(max_stt, page_max)

        next_turnpage = page.get("turnpage") or ""
        if not next_turnpage:
            grid_stop = "completed" if rows_seen else "no_turnpage"
            break
        if grid_total and rows_seen >= grid_total:
            grid_stop = "completed"
            break

        turnpage = next_turnpage
        current += 1
        _sleep_grid_delay()

    if grid_stop is None:
        grid_stop = "completed"

    if not rows_seen:
        return KeywordStats(
            filename=filename,
            keyword=keyword,
            field=field_norm,
            total=grid_total,
            saved=0,
            stopped_reason=grid_stop or "empty_grid",
        )

    saved_count = sum(1 for a in all_saved if a.txt_path)
    folder = keyword_output_dir(filename, keyword)
    output_dir = ""
    if saved_count or all_skipped:
        output_dir = str(folder.resolve())

    reason = export_stop or grid_stop
    if grid_stop and grid_stop not in ("completed",) and (
        export_stop in (None, "completed", "no_export_ids")
        or (export_stop or "").startswith("completed")
    ):
        reason = f"{export_stop or 'completed'}+grid_{grid_stop}"

    stats = build_keyword_stats(
        all_saved,
        filename=filename,
        keyword=keyword,
        field=field_norm,
        total=grid_total or rows_seen,
        output_dir=output_dir,
        stopped_reason=reason,
        miss_stt=all_miss,
        skipped_before_from=all_skipped,
        from_year=from_year,
        max_stt=max_stt,
    )
    if output_dir and max_stt:
        write_summary_txt(stats, folder=folder, max_stt=max_stt)
    return stats


def export_all(payload: ExportRequest) -> ExportResponse:
    session = _make_session(payload.cookie, payload.language)
    results: list[KeywordStats] = []

    for group in payload.search:
        for keyword in group.keyword:
            results.append(
                export_keyword(
                    session,
                    payload,
                    filename=group.filename,
                    keyword=keyword,
                    field=group.field,
                    from_year=group.from_year,
                )
            )

    total = sum(r.total for r in results)
    saved = sum(r.saved for r in results)
    miss_n = sum(len(r.miss) for r in results)
    success = saved > 0 or total > 0
    message = (
        f"ShowExport: {len(results)} keyword, saved={saved}, miss={miss_n}"
    )
    empty = [r for r in results if r.saved == 0]
    if empty:
        message += f" ({len(empty)} keyword empty)"

    if results:
        write_master_summary_txt(results, source="export")

    return ExportResponse(
        success=success,
        message=message,
        count=total,
        saved_count=saved,
        results=results,
    )
