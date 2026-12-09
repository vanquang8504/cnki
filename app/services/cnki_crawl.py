"""Crawl CNKI Oversea grid API: session cookie + turnpage pagination."""

from __future__ import annotations

import logging
import random
import time
from typing import Any

import requests

from app.schemas.search import (
    ArticleItem,
    CrawlRequest,
    CrawlResponse,
    KeywordStats,
)
from app.services.cnki_book import fetch_book_detail, is_book_resource
from app.services.cnki_detail_parse import (
    build_stable_article_url,
    parse_detail_page,
)
from app.services.cnki_parse import is_saveable_pub_date, parse_grid_page
from app.services.cnki_query import build_form_body, referer_for_language
from app.services.cnki_translate import CnkiTranslator, translate_article_fields
from app.services.txt_export import (
    NO_LINK_ABSTRACT,
    article_all_dedupe_keys,
    build_keyword_stats,
    load_saved_articles,
    lookup_saved_article,
    save_articles_txt,
    save_one_article_txt,
    write_master_summary_txt,
    write_summary_txt,
)

logger = logging.getLogger(__name__)

# CNKI rate-limit detail rất nhanh nếu delay ngắn / dùng token v= hết hạn
DETAIL_DELAY_MIN = 1.2
DETAIL_DELAY_MAX = 2.4
DETAIL_MAX_RETRIES = 5
DETAIL_RETRY_BACKOFF = 4.0
# Sau N fail liên tiếp: cooldown rồi tiếp tục (không abort cả list)
DETAIL_CONSECUTIVE_COOLDOWN = 4
DETAIL_COOLDOWN_SEC = 18.0
# Chỉ dừng cứng khi captcha thật
DETAIL_MAX_CONSECUTIVE_FAILS = 25
# Pass 2: retry lại mọi bài detail_ok=false
DETAIL_SECOND_PASS_COOLDOWN = 20.0
DETAIL_SECOND_PASS_RETRIES = 4

# Grid: empty_body / request lỗi → retry cùng page (tránh dừng sớm thiếu bài)
GRID_MAX_RETRIES = 6
GRID_RETRY_BACKOFF = 4.0
GRID_PAGE_DELAY_MIN = 8.0
GRID_PAGE_DELAY_MAX = 12.0
# Giữa chừng bị stub rỗng (html_len nhỏ) = rate-limit, không phải hết cookie
GRID_RATE_LIMIT_COOLDOWN = 45.0
GRID_RATE_LIMIT_ROUNDS = 3


def _sleep_detail_delay(*, backoff: float = 0) -> None:
    delay = random.uniform(DETAIL_DELAY_MIN, DETAIL_DELAY_MAX) + max(0.0, backoff)
    time.sleep(delay)


def _sleep_grid_delay(*, backoff: float = 0) -> None:
    delay = random.uniform(GRID_PAGE_DELAY_MIN, GRID_PAGE_DELAY_MAX) + max(
        0.0, backoff
    )
    time.sleep(delay)


def _detail_url_for(item: ArticleItem, *, language: str) -> str:
    """Ưu tiên detail.aspx ổn định nếu đã có dbcode/filename từ grid."""
    if item.dbcode and item.cnki_filename:
        return build_stable_article_url(
            dbcode=item.dbcode,
            cnki_filename=item.cnki_filename,
            language=language,
        )
    return item.url


_BOOK_DBCODES = (
    "BOOK",
    "BWDT",
    "CBBD",
    "WWBD",
    "OBFD",
    "BDZK",
)


def _pykm_from_url(url: str) -> str:
    if not url or "pykm=" not in url.lower():
        return ""
    try:
        from urllib.parse import parse_qs, urlparse

        qs = parse_qs(urlparse(url).query)
    except Exception:  # noqa: BLE001
        return ""
    return (qs.get("pykm") or qs.get("PYKM") or [""])[0].strip()


def _book_urls_from_pykm(pykm: str, *, language: str) -> list[str]:
    if not pykm:
        return []
    urls = [
        f"https://book.oversea.cnki.net/pubdetail?sysid=225&resid=6&pykm={pykm}",
        f"https://book.oversea.cnki.net/zh/pubdetail?sysid=225&resid=6&pykm={pykm}",
        f"https://book.oversea.cnki.net/en/pubdetail?sysid=225&resid=6&pykm={pykm}",
    ]
    for db in _BOOK_DBCODES:
        urls.append(
            build_stable_article_url(
                dbcode=db,
                cnki_filename=pykm,
                language=language,
            )
        )
    return urls


def _alternate_detail_urls(item: ArticleItem, *, language: str) -> list[str]:
    """
    Danh sách URL thử lần lượt:
    1) detail.aspx ổn định
    2) URL gốc từ grid (kcms2?v=) — sách / token session
    3) Biến thể book.oversea + detail.aspx theo pykm (nếu có)
    """
    urls: list[str] = []
    stable = _detail_url_for(item, language=language)
    if stable:
        urls.append(stable)
    raw = (item.url or "").strip()
    if raw and raw not in urls:
        if "kcms2" in raw or "v=" in raw.lower() or raw != stable:
            urls.append(raw)

    # filename kiểu OB... thường là sách Oversea
    fn = (item.cnki_filename or "").strip()
    if fn.upper().startswith("OB"):
        urls.extend(_book_urls_from_pykm(fn, language=language))
    pykm = _pykm_from_url(raw)
    if pykm:
        urls.extend(_book_urls_from_pykm(pykm, language=language))

    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out or [item.url]


def _classify_detail_html(html: str) -> str:
    """
    Phân loại HTML detail:

    - ``ok``: có nội dung parse được
    - ``not_found``: 「未找到相关数据」 / body rỗng (thường rate-limit / token)
    - ``captcha``: captcha / WAF thật
    """
    if not html or not html.strip():
        return "not_found"
    if "未找到相关数据" in html:
        return "not_found"
    lower = html.lower()
    markers = (
        "verifycode",
        "captcha",
        "人机验证",
        "安全验证",
        "access denied",
    )
    # "waf" quá rộng — chỉ tính khi không có title
    if any(m in lower for m in markers) and "title-one" not in lower:
        return "captcha"
    if "waf" in lower and "title-one" not in lower and "wx-tit" not in lower:
        return "captcha"
    return "ok"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/146.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9,vi;q=0.8",
    "Origin": "https://oversea.cnki.net",
    "Referer": "https://oversea.cnki.net/kns8s/advsearch?language=zh",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "X-Requested-With": "XMLHttpRequest",
}


def _make_session(cookie: str, language: str = "cn") -> requests.Session:
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    session.headers["Referer"] = referer_for_language(language)
    # Cookie jar thay vì header cứng — tránh xung đột Set-Cookie
    for part in cookie.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        session.cookies.set(name.strip(), value.strip(), domain=".cnki.net")
    # Đồng bộ UI language cookie nếu caller gửi language=en
    if language.lower().startswith("en"):
        session.cookies.set("OVERSEAdrlang", "English", domain=".cnki.net")
    return session


def _decode_html(resp: requests.Response) -> str:
    """Luôn ưu tiên UTF-8 (CNKI khai charset=UTF-8) — tránh mojibake."""
    raw = resp.content or b""
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        encoding = resp.apparent_encoding or "utf-8"
        return raw.decode(encoding, errors="replace")


def _fetch_page(
    session: requests.Session,
    url: str,
    keyword: str,
    *,
    language: str,
    page_num: int,
    page_size: int,
    turnpage: str,
    field: str | None = None,
) -> dict[str, Any]:
    body = build_form_body(
        keyword,
        language=language,
        page_num=page_num,
        page_size=page_size,
        turnpage=turnpage,
        field=field,
    )
    resp = session.post(url, data=body, timeout=60)
    resp.raise_for_status()
    html = _decode_html(resp)
    parsed = parse_grid_page(html)
    parsed["status_code"] = resp.status_code
    parsed["html_len"] = len(html)
    # Body rỗng = cookie/session hoặc language/QueryJson không khớp
    if not html.strip():
        parsed["blocked"] = True
        parsed["empty_body"] = True
    if "no-content" in html and "result-table-list" not in html:
        parsed["blocked"] = True
        parsed["empty_body"] = True
    return parsed


def _fetch_page_with_retries(
    session: requests.Session,
    url: str,
    keyword: str,
    *,
    language: str,
    page_num: int,
    page_size: int,
    turnpage: str,
    field: str | None = None,
) -> dict[str, Any]:
    """Retry khi empty_body / lỗi mạng — tránh dừng sớm thiếu bài so với total."""
    last_err: Exception | None = None
    last_page: dict[str, Any] = {
        "articles": [],
        "turnpage": "",
        "total": 0,
        "blocked": True,
        "empty_body": True,
    }
    for attempt in range(GRID_MAX_RETRIES):
        if attempt > 0:
            backoff = GRID_RETRY_BACKOFF * attempt
            logger.warning(
                "Grid retry %s/%s page=%s backoff=%.1fs keyword=%s",
                attempt + 1,
                GRID_MAX_RETRIES,
                page_num,
                backoff,
                keyword,
            )
            _sleep_grid_delay(backoff=backoff)
        try:
            page = _fetch_page(
                session,
                url,
                keyword,
                language=language,
                page_num=page_num,
                page_size=page_size,
                turnpage=turnpage,
                field=field,
            )
        except requests.RequestException as exc:
            last_err = exc
            logger.warning(
                "Grid request error page=%s attempt=%s err=%s",
                page_num,
                attempt + 1,
                exc,
            )
            continue

        last_page = page
        if page.get("empty_body"):
            logger.warning(
                "Grid empty_body page=%s attempt=%s html_len=%s",
                page_num,
                attempt + 1,
                page.get("html_len"),
            )
            continue
        if page.get("blocked") and not page.get("articles"):
            # Captcha thật — không spam retry
            return page
        return page

    if last_err is not None and last_page.get("empty_body"):
        last_page["request_error"] = str(last_err)
    return last_page


def _empty_detail(
    *,
    status: str = "not_found",
    captcha: bool = False,
    final_url: str = "",
    pykm: str = "",
) -> dict[str, Any]:
    return {
        "title": "",
        "author": "",
        "affiliation": "",
        "keywords": "",
        "abstract": "",
        "cnki_filename": pykm,
        "dbcode": "",
        "ok": False,
        "empty_body": True,
        "status": status,
        "captcha": captcha,
        "final_url": final_url,
        "pykm": pykm,
    }


def _fetch_article_detail(
    session: requests.Session,
    article_url: str,
    *,
    language: str,
) -> dict[str, Any]:
    """GET trang abstract; giữ cookie session từ grid crawl."""
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": referer_for_language(language),
    }
    # book.oversea đôi khi chậm hơn oversea.cnki.net
    timeout = 90 if "book." in article_url else 60
    try:
        resp = session.get(
            article_url,
            headers=headers,
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.Timeout:
        return _empty_detail(status="timeout", final_url=article_url)
    except requests.RequestException as exc:
        return _empty_detail(
            status="request_error",
            final_url=article_url,
        ) | {"error": str(exc)}

    final_url = str(resp.url or article_url)
    pykm = _pykm_from_url(final_url) or _pykm_from_url(article_url)

    # 404 sách / token hết hạn — không raise, để retry URL khác
    if resp.status_code == 404:
        return _empty_detail(
            status="http_404",
            final_url=final_url,
            pykm=pykm,
        )
    try:
        resp.raise_for_status()
    except requests.HTTPError:
        return _empty_detail(
            status=f"http_{resp.status_code}",
            final_url=final_url,
            pykm=pykm,
        )

    html = _decode_html(resp)
    status = _classify_detail_html(html)
    if status != "ok":
        return _empty_detail(
            status=status,
            captcha=status == "captcha",
            final_url=final_url,
            pykm=pykm,
        )
    parsed = parse_detail_page(html)
    if not parsed.get("ok"):
        # Trang sách đôi khi layout khác — vẫn trả pykm để thử URL khác
        parsed.update(
            _empty_detail(
                status="not_found",
                final_url=final_url,
                pykm=pykm,
            )
        )
        return parsed
    parsed["empty_body"] = False
    parsed["status"] = "ok"
    parsed["captcha"] = False
    parsed["final_url"] = final_url
    parsed["pykm"] = pykm
    if pykm and not parsed.get("cnki_filename"):
        parsed["cnki_filename"] = pykm
    return parsed


def enrich_articles_with_detail(
    session: requests.Session,
    articles: list[ArticleItem],
    *,
    language: str,
    filename: str,
    keyword: str,
    translate: bool = False,
    from_year: int | None = None,
    saved_by_key: dict[str, ArticleItem] | None = None,
    memory_by_key: dict[str, ArticleItem] | None = None,
) -> tuple[list[ArticleItem], str | None]:
    """
    Fetch detail từng bài; **mỗi bài ok ghi txt ngay** (không đợi hết list).

    - ``resource_type=Books`` → API ``book.oversea.../publication/info`` (pykm).
    - Journal: URL ``detail.aspx?dbcode&filename`` (từ grid), tránh token ``v=``.
    - Đã có trên disk / session (cùng ``dbcode:filename``) → **skip** HTTP.
    - Fail liên tiếp → cooldown rồi tiếp tục; chỉ dừng cứng khi captcha.
    - Pass 2: retry lại mọi ``detail_ok=false``.
    """
    enriched: list[ArticleItem] = []
    translator = CnkiTranslator(session) if translate else None
    consecutive_fails = 0
    detail_stop: str | None = None
    disk = saved_by_key or {}
    memory = memory_by_key if memory_by_key is not None else {}

    def _persist(article: ArticleItem, *, seq: int) -> ArticleItem:
        stt = article.grid_stt or seq
        article = article.model_copy(update={"grid_stt": stt})
        if not is_saveable_pub_date(article.pub_date, from_year=from_year):
            for done_key in article_all_dedupe_keys(article):
                memory[done_key] = article
                disk[done_key] = article
            return article
        saved = save_one_article_txt(
            article,
            filename=filename,
            keyword=keyword,
            index=stt,
        )
        # Đăng ký đủ alias (pykm / nolink / title) — tránh sách bị coi là bài mới
        for done_key in article_all_dedupe_keys(saved):
            memory[done_key] = saved
            disk[done_key] = saved
        return saved

    def _save_no_link(item: ArticleItem, *, seq: int) -> ArticleItem:
        """Sách/bài không có href — ghi txt metadata grid, không gọi detail."""
        done = item.model_copy(
            update={
                "detail_ok": True,
                "url": "",
                "title": item.title or "",
                "author": item.author or "",
                "affiliation": item.affiliation or "",
                "keywords": item.keywords or "",
                "abstract": NO_LINK_ABSTRACT,
                "translated": False,
            }
        )
        logger.info(
            "No-link grid save seq=%s title=%s resource=%s",
            seq,
            done.title[:60],
            done.resource_type,
        )
        return _persist(done, seq=seq)

    def _apply_detail(
        item: ArticleItem,
        detail: dict[str, Any],
        *,
        seq: int,
    ) -> ArticleItem:
        dbcode = detail.get("dbcode") or item.dbcode or ""
        cnki_filename = detail.get("cnki_filename") or item.cnki_filename or ""
        book_url = (detail.get("url") or "").strip()
        if book_url and is_book_resource(item.resource_type):
            stable_url = book_url
        else:
            stable_url = _detail_url_for(
                item.model_copy(
                    update={"dbcode": dbcode, "cnki_filename": cnki_filename}
                ),
                language=language,
            )
        updates: dict[str, Any] = {
            "detail_ok": True,
            "url": stable_url,
            "title": detail.get("title") or item.title or "",
            "author": detail.get("author") or item.author or "",
            "affiliation": detail.get("affiliation") or "",
            "keywords": detail.get("keywords") or "",
            "abstract": detail.get("abstract") or "",
            "dbcode": dbcode,
            "cnki_filename": cnki_filename,
            "resource_type": item.resource_type,
            "translated": False,
        }
        if translator is not None:
            updates.update(translate_article_fields(updates, translator))
        return _persist(item.model_copy(update=updates), seq=seq)

    def _fetch_book_with_retries(
        item: ArticleItem,
        *,
        max_retries: int = DETAIL_MAX_RETRIES,
    ) -> dict[str, Any]:
        last: dict[str, Any] = {
            "ok": False,
            "empty_body": True,
            "status": "not_found",
            "captcha": False,
        }
        for attempt in range(max_retries):
            if attempt > 0:
                backoff = DETAIL_RETRY_BACKOFF * min(attempt, 4)
                logger.info(
                    "Book API retry %s/%s backoff=%.1fs url=%s",
                    attempt + 1,
                    max_retries,
                    backoff,
                    item.url,
                )
                _sleep_detail_delay(backoff=backoff)
            last = fetch_book_detail(
                session,
                url=item.url,
                cnki_filename=item.cnki_filename,
            )
            if last.get("ok") and not last.get("empty_body"):
                return last
        return last

    def _fetch_with_retries(
        item: ArticleItem,
        *,
        max_retries: int = DETAIL_MAX_RETRIES,
    ) -> dict[str, Any]:
        if is_book_resource(item.resource_type):
            return _fetch_book_with_retries(item, max_retries=max_retries)

        urls = _alternate_detail_urls(item, language=language)
        last: dict[str, Any] = {
            "ok": False,
            "empty_body": True,
            "status": "not_found",
            "captcha": False,
        }
        tried: set[str] = set()
        attempt = 0
        url_idx = 0
        while attempt < max_retries:
            if url_idx >= len(urls):
                url_idx = 0
            detail_url = urls[url_idx]
            url_idx += 1
            if detail_url in tried and len(tried) >= len(urls):
                detail_url = urls[attempt % len(urls)]
            tried.add(detail_url)
            if attempt > 0:
                backoff = DETAIL_RETRY_BACKOFF * min(attempt, 4)
                logger.info(
                    "Detail retry %s/%s backoff=%.1fs url=%s",
                    attempt + 1,
                    max_retries,
                    backoff,
                    detail_url,
                )
                _sleep_detail_delay(backoff=backoff)
            last = _fetch_article_detail(
                session,
                detail_url,
                language=language,
            )
            if last.get("captcha"):
                return last
            if last.get("ok") and not last.get("empty_body"):
                return last
            # Redirect sách (lỡ miss resource_type) → chuyển sang book API
            pykm = (last.get("pykm") or "").strip()
            if pykm:
                book_detail = fetch_book_detail(
                    session,
                    url=item.url,
                    cnki_filename=pykm,
                )
                if book_detail.get("ok") and not book_detail.get("empty_body"):
                    return book_detail
                for extra in _book_urls_from_pykm(pykm, language=language):
                    if extra not in tried and extra not in urls:
                        urls.append(extra)
            attempt += 1
        return last

    def _process_one(
        item: ArticleItem,
        *,
        seq: int,
        max_retries: int = DETAIL_MAX_RETRIES,
        stop_on_captcha: bool = True,
    ) -> tuple[ArticleItem, str | None]:
        nonlocal consecutive_fails
        # Không có link chi tiết → ghi txt cơ bản, bỏ qua HTTP
        if not (item.url or "").strip():
            # [CACHE TẮT] Bỏ comment khối dưới để dùng lại cache cho bài không link
            # cached_nolink = lookup_saved_article(memory, item) or lookup_saved_article(
            #     disk, item
            # )
            # if cached_nolink is not None:
            #     return _persist(
            #         item.model_copy(
            #             update={
            #                 "detail_ok": True,
            #                 "title": cached_nolink.title or item.title,
            #                 "author": cached_nolink.author or item.author,
            #                 "abstract": cached_nolink.abstract or NO_LINK_ABSTRACT,
            #                 "txt_path": cached_nolink.txt_path,
            #             }
            #         ),
            #         seq=seq,
            #     ), None
            consecutive_fails = 0
            return _save_no_link(item, seq=seq), None

        # [CACHE TẮT] Bỏ comment khối dưới để skip HTTP khi bài đã có trong memory/disk
        # cached = lookup_saved_article(memory, item) or lookup_saved_article(disk, item)
        # if cached is not None:
        #     hit_keys = article_all_dedupe_keys(item)
        #     in_memory = any(k in memory for k in hit_keys)
        #     logger.info(
        #         "Detail skip duplicate keys=%s src=%s",
        #         hit_keys[:2],
        #         "memory" if in_memory else "disk",
        #     )
        #     reused = item.model_copy(
        #         update={
        #             "detail_ok": True,
        #             "url": cached.url or item.url,
        #             "title": cached.title or item.title,
        #             "author": cached.author or item.author,
        #             "affiliation": cached.affiliation,
        #             "keywords": cached.keywords,
        #             "abstract": cached.abstract,
        #             "dbcode": cached.dbcode or item.dbcode,
        #             "cnki_filename": cached.cnki_filename or item.cnki_filename,
        #             "resource_type": item.resource_type
        #             or getattr(cached, "resource_type", "")
        #             or "",
        #             "translated": cached.translated,
        #             "txt_path": cached.txt_path if not in_memory else "",
        #         }
        #     )
        #     reused = _persist(reused, seq=seq)
        #     consecutive_fails = 0
        #     return reused, None

        detail = _fetch_with_retries(item, max_retries=max_retries)

        if detail.get("captcha"):
            logger.warning(
                "Detail captcha/WAF url=%s",
                _detail_url_for(item, language=language),
            )
            consecutive_fails += 1
            if stop_on_captcha:
                return (
                    item.model_copy(update={"detail_ok": False}),
                    "detail_captcha_or_blocked",
                )
            return item.model_copy(update={"detail_ok": False}), None

        if detail.get("empty_body") or not detail.get("ok"):
            logger.warning(
                "Detail empty/not_found url=%s status=%s",
                _detail_url_for(item, language=language),
                detail.get("status"),
            )
            consecutive_fails += 1
            if consecutive_fails % DETAIL_CONSECUTIVE_COOLDOWN == 0:
                logger.warning(
                    "Detail cooldown %.0fs after %s consecutive fails",
                    DETAIL_COOLDOWN_SEC,
                    consecutive_fails,
                )
                time.sleep(DETAIL_COOLDOWN_SEC)
            # Không abort list — pass 2 sẽ retry; chỉ ghi cờ nếu fail quá nhiều
            stop = None
            if consecutive_fails >= DETAIL_MAX_CONSECUTIVE_FAILS:
                stop = f"detail_empty_x{consecutive_fails}"
                # Reset counter để pass còn lại / pass 2 vẫn chạy
                consecutive_fails = 0
                time.sleep(DETAIL_COOLDOWN_SEC)
            return item.model_copy(update={"detail_ok": False}), stop

        consecutive_fails = 0
        return _apply_detail(item, detail, seq=seq), None

    # ---- Pass 1 ----
    for idx, item in enumerate(articles):
        seq = item.grid_stt or (idx + 1)
        done, stop = _process_one(item, seq=seq)
        enriched.append(done)
        if stop == "detail_captcha_or_blocked":
            detail_stop = stop
            # Đánh dấu phần còn lại fail tạm — pass 2 vẫn thử lại
            for rest in articles[idx + 1 :]:
                enriched.append(rest.model_copy(update={"detail_ok": False}))
            break
        if stop and detail_stop is None:
            detail_stop = stop
        if idx < len(articles) - 1 and done.detail_ok:
            _sleep_detail_delay()
        elif idx < len(articles) - 1 and not done.detail_ok:
            _sleep_detail_delay(backoff=DETAIL_RETRY_BACKOFF)

    # ---- Pass 2: retry mọi bài còn fail ----
    failed_idxs = [i for i, a in enumerate(enriched) if not a.detail_ok]
    if failed_idxs and detail_stop != "detail_captcha_or_blocked":
        logger.info(
            "Detail second pass filename=%s keyword=%s failed=%s",
            filename,
            keyword,
            len(failed_idxs),
        )
        time.sleep(DETAIL_SECOND_PASS_COOLDOWN)
        consecutive_fails = 0
        for n, idx in enumerate(failed_idxs):
            item = enriched[idx]
            # Giữ title/author grid đã parse
            done, stop = _process_one(
                item,
                seq=item.grid_stt or (idx + 1),
                max_retries=DETAIL_SECOND_PASS_RETRIES,
                stop_on_captcha=True,
            )
            enriched[idx] = done
            if stop == "detail_captcha_or_blocked":
                detail_stop = stop
                break
            if n < len(failed_idxs) - 1:
                _sleep_detail_delay(backoff=1.0)

    still_failed = sum(1 for a in enriched if not a.detail_ok)
    if still_failed:
        logger.warning(
            "Detail still failed after retries filename=%s keyword=%s count=%s "
            "(không ghi txt)",
            filename,
            keyword,
            still_failed,
        )
        if detail_stop is None:
            detail_stop = f"detail_partial_fail_x{still_failed}"

    return enriched, detail_stop


def crawl_keyword(
    session: requests.Session,
    *,
    url: str,
    filename: str,
    keyword: str,
    language: str,
    page_num: int,
    page_size: int,
    max_pages: int | None,
    fetch_detail: bool = True,
    translate: bool = False,
    field: str | None = None,
    from_year: int | None = None,
    memory_by_key: dict[str, ArticleItem] | None = None,
) -> KeywordStats:
    articles: list[ArticleItem] = []
    turnpage = ""
    total = 0
    current = page_num
    page_to = page_num - 1
    stopped_reason: str | None = None
    pages_fetched = 0

    while True:
        if max_pages is not None and pages_fetched >= max_pages:
            stopped_reason = "max_pages"
            break

        logger.info(
            "CNKI fetch filename=%s keyword=%s field=%s page=%s turnpage=%s",
            filename,
            keyword,
            field or "SU",
            current,
            "yes" if turnpage else "no",
        )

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

        # Đã lấy được trang trước mà empty → gần như chắc rate-limit:
        # cooldown dài rồi retry thêm vài vòng trước khi bỏ keyword.
        rate_round = 0
        while (
            page.get("empty_body")
            and pages_fetched > 0
            and rate_round < GRID_RATE_LIMIT_ROUNDS
        ):
            rate_round += 1
            logger.warning(
                "Grid rate-limit page=%s round=%s/%s cooldown=%.0fs "
                "got=%s keyword=%s",
                current,
                rate_round,
                GRID_RATE_LIMIT_ROUNDS,
                GRID_RATE_LIMIT_COOLDOWN,
                len(articles),
                keyword,
            )
            time.sleep(GRID_RATE_LIMIT_COOLDOWN)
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

        if page.get("request_error") and page.get("empty_body"):
            stopped_reason = f"request_error: {page['request_error']}"
            break

        if page.get("empty_body"):
            if pages_fetched > 0:
                stopped_reason = (
                    f"rate_limit:empty_page_{current}"
                    f":got_{len(articles)}"
                )
            else:
                stopped_reason = (
                    "empty_response: cookie hết hạn hoặc language không khớp "
                    "session (thử language=cn nếu cookie OVERSEAdrlang=Chinese)"
                )
            break

        if page["blocked"] and not page["articles"]:
            stopped_reason = "captcha_or_blocked"
            break

        if page["total"]:
            total = page["total"]

        batch: list[ArticleItem] = page["articles"]
        if not batch:
            # Có thể transient — nếu chưa đủ total thì coi như empty sau retry
            if total and len(articles) < total:
                stopped_reason = (
                    f"empty_page_before_total:{len(articles)}/{total}"
                )
            else:
                stopped_reason = stopped_reason or "empty_page"
            break

        base_stt = (current - 1) * page_size
        for i, art in enumerate(batch):
            if not art.grid_stt:
                batch[i] = art.model_copy(update={"grid_stt": base_stt + i + 1})

        # Giữ đúng thứ tự/STT như web — không bỏ row trùng giữa các trang
        articles.extend(batch)

        page_to = current
        pages_fetched += 1

        # Hết dữ liệu theo total
        if total and len(articles) >= total:
            stopped_reason = "completed"
            break

        next_turnpage = page["turnpage"]
        if not next_turnpage:
            # Không có token trang kế → dừng
            if total and len(articles) < total:
                stopped_reason = (
                    f"no_turnpage_short:{len(articles)}/{total}"
                )
            else:
                stopped_reason = "no_turnpage"
            break

        turnpage = next_turnpage
        current += 1
        _sleep_grid_delay()

    if stopped_reason is None:
        stopped_reason = "completed"

    # Cảnh báo nếu grid thiếu so với total CNKI báo
    if total and len(articles) < total and stopped_reason == "completed":
        stopped_reason = f"short_of_total:{len(articles)}/{total}"
    elif total and len(articles) < total and "short" not in (stopped_reason or ""):
        if stopped_reason in ("completed", "no_turnpage", "empty_page"):
            stopped_reason = f"{stopped_reason}:short:{len(articles)}/{total}"
        logger.warning(
            "Grid short of total filename=%s keyword=%s got=%s total=%s reason=%s",
            filename,
            keyword,
            len(articles),
            total,
            stopped_reason,
        )

    if fetch_detail and articles:
        # [CACHE TẮT] Bỏ comment dòng dưới (và xoá dòng ``= {}``) để đọc cache từ disk
        # saved_by_key = load_saved_articles(filename, keyword)
        saved_by_key: dict[str, ArticleItem] = {}
        logger.info(
            "CNKI detail fetch filename=%s keyword=%s count=%s cached_disk=%s",
            filename,
            keyword,
            len(articles),
            len(saved_by_key),
        )
        articles, detail_stop = enrich_articles_with_detail(
            session,
            articles,
            language=language,
            filename=filename,
            keyword=keyword,
            translate=translate,
            from_year=from_year,
            saved_by_key=saved_by_key,
            memory_by_key=memory_by_key,
        )
        # Grid xong nhưng detail lỗi → gắn thêm lý do
        if detail_stop:
            reason = stopped_reason or "completed"
            if "+" not in reason:
                stopped_reason = f"{reason}+{detail_stop}"

    # Gán STT dự phòng + lọc năm khi thống kê
    for i, art in enumerate(articles):
        stt = art.grid_stt or (i + 1)
        if art.grid_stt != stt:
            articles[i] = art.model_copy(update={"grid_stt": stt})

    skipped_old = [
        a.grid_stt
        for a in articles
        if a.grid_stt
        and not is_saveable_pub_date(a.pub_date, from_year=from_year)
    ]

    articles, output_dir = save_articles_txt(
        articles,
        filename=filename,
        keyword=keyword,
        from_year=from_year,
    )
    saved_count = sum(1 for a in articles if a.txt_path)
    detail_ok_count = sum(1 for a in articles if a.detail_ok)
    max_stt = max((a.grid_stt for a in articles if a.grid_stt), default=0)

    logger.info(
        "CNKI done filename=%s keyword=%s grid=%s total=%s detail_ok=%s saved=%s reason=%s",
        filename,
        keyword,
        len(articles),
        total,
        detail_ok_count,
        saved_count,
        stopped_reason,
    )

    stats = build_keyword_stats(
        [a for a in articles if a.txt_path],
        filename=filename,
        keyword=keyword,
        field=field or "",
        total=total or len(articles),
        output_dir=str(output_dir) if saved_count else "",
        stopped_reason=stopped_reason,
        skipped_before_from=skipped_old,
        from_year=from_year,
        max_stt=max_stt,
        miss_stt=[
            a.grid_stt
            for a in articles
            if a.grid_stt
            and not a.detail_ok
            and is_saveable_pub_date(a.pub_date, from_year=from_year)
        ],
    )
    if saved_count and max_stt:
        write_summary_txt(stats, folder=output_dir, max_stt=max_stt)
    return stats


def crawl_all(payload: CrawlRequest) -> CrawlResponse:
    session = _make_session(payload.cookie, payload.language)
    results: list[KeywordStats] = []
    # Cache detail trong cùng request — bài trùng giữa 2 keyword không gọi CNKI lại
    # [CACHE TẮT] Bỏ comment dòng dưới (và xoá dòng ``= None``) để share cache giữa các keyword
    # memory_by_key: dict[str, ArticleItem] = {}
    memory_by_key: dict[str, ArticleItem] | None = None

    for group in payload.search:
        for keyword in group.keyword:
            result = crawl_keyword(
                session,
                url=payload.url,
                filename=group.filename,
                keyword=keyword,
                language=payload.language,
                page_num=payload.pageNum,
                page_size=payload.pageSize,
                max_pages=payload.max_pages,
                fetch_detail=payload.fetch_detail,
                translate=payload.translate,
                field=group.field,
                from_year=group.from_year,
                memory_by_key=memory_by_key,
            )
            results.append(result)

    total_articles = sum(r.total for r in results)
    total_saved = sum(r.saved for r in results)
    failed = [
        r
        for r in results
        if r.saved == 0 and r.stopped_reason not in ("completed", None)
    ]
    if not results:
        return CrawlResponse(
            success=False,
            message="Không có keyword để crawl",
            count=0,
            saved_count=0,
            results=[],
        )

    success = total_saved > 0 or any(r.total > 0 for r in results)
    miss_total = sum(len(r.miss) for r in results)
    message = (
        f"Crawl {len(results)} keyword: saved={total_saved}, "
        f"miss={miss_total}"
    )
    if failed:
        message += f" ({len(failed)} keyword lỗi/empty)"
    short = [r for r in results if r.total and r.saved < r.total]
    if short:
        bits = ", ".join(f"{r.keyword}:{r.saved}/{r.total}" for r in short)
        message += f" — thiếu: {bits}"

    if results:
        write_master_summary_txt(results, source="crawl")

    return CrawlResponse(
        success=success,
        message=message,
        count=total_articles,
        saved_count=total_saved,
        results=results,
    )
