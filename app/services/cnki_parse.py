"""Parse CNKI grid HTML (#gridTable) thành danh sách bài viết + turnpage."""

from __future__ import annotations

import re
from html import unescape
from typing import Any
from urllib.parse import urlencode, urljoin

from bs4 import BeautifulSoup

from app.schemas.search import ArticleItem

BASE_URL = "https://oversea.cnki.net"
ZERO_WIDTH_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad"
    r"\u061c\u180e\u034f\u17b4\u17b5"
    r"\u2300-\u23ff]"  # misc technical (CNKI anti-copy markers)
)
WHITESPACE_RE = re.compile(r"\s+")
def normalize_pub_date(raw: str) -> str:
    """Chuẩn hóa ngày CNKI → ``YYYY-MM-DD`` (thiếu phần → 01)."""
    text = WHITESPACE_RE.sub("", (raw or "").strip())
    if not text:
        return ""
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.match(r"^(\d{4})[./](\d{1,2})[./](\d{1,2})", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.match(r"^(\d{4})(\d{2})$", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-01"
    m = re.match(r"^(\d{4})$", text)
    if m:
        return f"{m.group(1)}-01-01"
    m = re.search(r"(19|20)\d{2}", text)
    if m:
        return f"{m.group(0)}-01-01"
    return ""


def pub_year(pub_date: str) -> int | None:
    d = normalize_pub_date(pub_date)
    if len(d) >= 4 and d[:4].isdigit():
        return int(d[:4])
    return None


def min_date_from_year(from_year: int | None) -> str | None:
    """``from_year`` → ``YYYY-01-01``; ``None`` = không lọc."""
    if from_year is None:
        return None
    return f"{int(from_year):04d}-01-01"


def is_saveable_pub_date(
    pub_date: str,
    *,
    from_year: int | None = None,
    min_date: str | None = None,
) -> bool:
    """
    True nếu không lọc, chưa rõ ngày, hoặc ngày ≥ mốc.

    ``from_year=1998`` ⇔ mốc ``1998-01-01``. ``None`` = giữ mọi bài.
    """
    cutoff = min_date or min_date_from_year(from_year)
    if not cutoff:
        return True
    d = normalize_pub_date(pub_date)
    if not d:
        return True
    return d >= cutoff


def build_stable_article_url(
    *,
    dbcode: str,
    cnki_filename: str,
    language: str = "en",
) -> str:
    """URL ổn định theo dbcode + filename (không dùng token ``v=`` ephemeral)."""
    lang = "EN" if language.lower().startswith("en") else "CHS"
    query = urlencode(
        {
            "dbcode": dbcode,
            "filename": cnki_filename,
            "uniplatform": "OVERSEA",
            "language": lang,
        }
    )
    return f"https://oversea.cnki.net/kcms/detail/detail.aspx?{query}"


_BOOK_PYKM_RE = re.compile(r"^OB\d+", re.I)
_BOOK_RESOURCE = frozenset(
    {"books", "book", "图书", "電子書", "电子书"}
)


def build_book_pubdetail_url(pykm: str, *, language: str = "en") -> str:
    """URL trang sách Oversea (pubdetail) từ pykm ``OB…``."""
    code = (pykm or "").strip()
    if not code:
        return ""
    lang = "en" if language.lower().startswith("en") else "zh"
    return (
        f"https://book.oversea.cnki.net/{lang}/pubdetail"
        f"?sysid=225&resid=6&pykm={code}"
    )


def prefer_article_url(
    *candidates: str,
    dbcode: str = "",
    cnki_filename: str = "",
    resource_type: str = "",
    language: str = "en",
    stable_first: bool = False,
) -> str:
    """
    Chọn URL dùng được.

    - ``stable_first=True`` (parse grid / crawl): ưu tiên detail.aspx / pubdetail
      khi đã có dbcode+filename (tránh token ``v=``).
    - ``stable_first=False`` (merge export): giữ URL ShowExport nếu có, không
      thì URL lưới, không thì dựng từ id.
    """
    db = (dbcode or "").strip()
    fn = (cnki_filename or "").strip()
    is_book = (resource_type or "").strip().lower() in _BOOK_RESOURCE

    stable = ""
    if fn and _BOOK_PYKM_RE.match(fn):
        stable = build_book_pubdetail_url(fn, language=language)
    elif db and fn:
        stable = build_stable_article_url(
            dbcode=db, cnki_filename=fn, language=language
        )

    if stable_first and stable:
        return stable

    for raw in candidates:
        u = (raw or "").strip()
        if u.lower().startswith("http"):
            return u

    return stable


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    text = unescape(value)
    text = ZERO_WIDTH_RE.sub("", text)
    text = WHITESPACE_RE.sub(" ", text)
    return text.strip()


def parse_turnpage(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    el = soup.select_one("#hidTurnPage")
    if not el:
        return ""
    return (el.get("value") or "").strip()


def parse_total(html: str) -> int:
    soup = BeautifulSoup(html, "lxml")
    # CNKI: <span class="pagerTitleCell">Total: <em>410</em> articles</span>
    em = soup.select_one(".pagerTitleCell em")
    if em:
        nums = re.findall(r"\d+", clean_text(em.get_text()).replace(",", ""))
        if nums:
            return int(nums[0])

    cell = soup.select_one(".pagerTitleCell")
    if cell:
        text = clean_text(cell.get_text(" ", strip=True))
        m = re.search(
            r"(?:共找到|Total)\s*[:：]?\s*([\d,]+)",
            text,
            flags=re.I,
        )
        if m:
            return int(m.group(1).replace(",", ""))

    # Fallback toàn trang
    m = re.search(
        r"(?:共找到|Total)\s*[:：]?\s*([\d,]+)\s*(?:条|articles?)",
        soup.get_text(" ", strip=True),
        flags=re.I,
    )
    if m:
        return int(m.group(1).replace(",", ""))
    return 0


def is_captcha_or_blocked(html: str) -> bool:
    lower = html.lower()
    markers = (
        "verifycode",
        "captcha",
        "人机验证",
        "安全验证",
        "access denied",
        "waf",
    )
    return any(m in lower for m in markers) and (
        "result-table-list" not in lower and 'id="gridtable"' not in lower
    )


def parse_articles(html: str) -> list[ArticleItem]:
    soup = BeautifulSoup(html, "lxml")
    table = soup.select_one("#gridTable table.result-table-list")
    if table is None:
        table = soup.select_one("table.result-table-list")
    if table is None:
        return []

    articles: list[ArticleItem] = []
    for row in table.select("tbody tr"):
        name_td = row.select_one("td.name")
        if name_td is None:
            continue

        # Giữ mọi row có cột name — kể cả không tiêu đề / không link (STT khớp web)
        # Bỏ watermark anti-copy ``span.hrc`` (thường chèn chữ「知网」vào giữa title)
        for hrc in name_td.select("span.hrc, .hrc"):
            hrc.decompose()
        link = name_td.select_one("a.fz14") or name_td.select_one("a[href]")
        title = ""
        href = ""
        if link is not None:
            # strip=False: tránh mất chữ CJK kẹp ký tự ẩn anti-copy giữa các node
            title = clean_text(link.get_text(""))
            href = (link.get("href") or "").strip()
        if not title:
            title = clean_text(name_td.get_text(""))

        author = ""
        author_label = row.select_one("td.author label, td.author .authorinfo")
        if author_label is not None:
            author = clean_text(author_label.get_text(" ", strip=True))

        resource_type = ""
        data_td = row.select_one("td.data")
        if data_td is not None:
            resource_type = clean_text(data_td.get_text(" ", strip=True))

        # Favorite icon mang dbcode + filename ổn định (không phụ thuộc token v=)
        collect = row.select_one(
            "a.icon-collect[data-filename], a[data-filename][data-dbname]"
        )
        dbcode = ""
        cnki_filename = ""
        if collect is not None:
            dbcode = (collect.get("data-dbname") or "").strip()
            cnki_filename = (collect.get("data-filename") or "").strip()

        # Token export (ShowExport FileName) — checkbox chọn bài
        export_id = ""
        cb = row.select_one("td.seq input.cbItem, input.cbItem")
        if cb is not None:
            export_id = (cb.get("value") or "").strip()

        # STT hiển thị trên lưới (số trong td.seq)
        grid_stt = 0
        seq_td = row.select_one("td.seq")
        if seq_td is not None:
            nums = re.findall(r"\d+", seq_td.get_text(" ", strip=True))
            if nums:
                try:
                    grid_stt = int(nums[-1])
                except ValueError:
                    grid_stt = 0

        pub_date = ""
        date_td = row.select_one("td.date")
        if date_td is not None:
            pub_date = normalize_pub_date(date_td.get_text(" ", strip=True))

        # Không link / javascript → để trống, enrich sẽ ghi no-link txt
        if not href or href.startswith("javascript:"):
            raw_url = ""
        else:
            raw_url = urljoin(BASE_URL, href.replace("&amp;", "&"))

        # Cùng logic crawl: journal → detail.aspx; sách OB → pubdetail; else href
        url = prefer_article_url(
            raw_url,
            dbcode=dbcode,
            cnki_filename=cnki_filename,
            resource_type=resource_type,
            language="en",
            stable_first=True,
        )

        articles.append(
            ArticleItem(
                url=url,
                grid_url=raw_url,
                title=title,
                author=author,
                dbcode=dbcode,
                cnki_filename=cnki_filename,
                resource_type=resource_type,
                export_id=export_id,
                pub_date=pub_date,
                grid_stt=grid_stt,
            )
        )
    return articles


def parse_export_ids(html: str) -> list[str]:
    """Chỉ lấy ``input.cbItem`` value — đủ để gọi ShowExport."""
    soup = BeautifulSoup(html, "lxml")
    table = soup.select_one("#gridTable table.result-table-list")
    if table is None:
        table = soup.select_one("table.result-table-list")
    if table is None:
        return []
    ids: list[str] = []
    for cb in table.select("input.cbItem"):
        value = (cb.get("value") or "").strip()
        if value:
            ids.append(value)
    return ids


def parse_grid_page(html: str) -> dict[str, Any]:
    return {
        "articles": parse_articles(html),
        "turnpage": parse_turnpage(html),
        "total": parse_total(html),
        "blocked": is_captcha_or_blocked(html),
    }
