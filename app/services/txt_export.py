"""Ghi bài CNKI ra folder + file .txt (tên file = tiêu đề)."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app.schemas.search import ArticleItem, KeywordStats

logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_ROOT = Path("download")
MASTER_SUMMARY_NAME = "Tong_ket_tong_hop.txt"
INVALID_PATH_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WHITESPACE_RE = re.compile(r"\s+")
MAX_TITLE_LEN = 120
INDEX_NAME = ".cnki_index.json"
DETAIL_FAIL_MARKER = "(detail fetch failed — metadata from search grid)"
EXPORT_MISS_MARKER = "Không lấy được ShowExport"
NO_LINK_NOTE = "Không có đường dẫn (CNKI không cung cấp link chi tiết)"
NO_LINK_ABSTRACT = (
    "Không có link chi tiết trên CNKI — chỉ lưu metadata từ kết quả tìm kiếm."
)
EMPTY_TITLE = "Không có tiêu đề"


def _has_keywords(article: ArticleItem) -> bool:
    return bool((article.keywords or "").strip())


def _has_real_abstract(article: ArticleItem) -> bool:
    text = (article.abstract or "").strip()
    if not text:
        return False
    if DETAIL_FAIL_MARKER in text:
        return False
    if EXPORT_MISS_MARKER in text:
        return False
    if text == NO_LINK_ABSTRACT:
        return False
    return True


def _is_miss_article(article: ArticleItem) -> bool:
    if not article.detail_ok:
        return True
    text = (article.abstract or "").strip()
    if DETAIL_FAIL_MARKER in text or EXPORT_MISS_MARKER in text:
        return True
    return False


def build_keyword_stats(
    articles: list[ArticleItem],
    *,
    filename: str,
    keyword: str,
    field: str = "",
    total: int = 0,
    output_dir: str = "",
    stopped_reason: str | None = None,
    miss_stt: list[int] | None = None,
    skipped_before_from: list[int] | None = None,
    from_year: int | None = None,
    max_stt: int = 0,
    stt_start: int = 1,
) -> KeywordStats:
    """Thống kê gọn theo keyword (STT = ``grid_stt`` hoặc thứ tự)."""
    missing_kw: list[int] = []
    missing_abs: list[int] = []
    miss: list[int] = []
    with_kw = 0
    with_abs = 0
    saved = 0
    computed_max = max_stt

    for offset, art in enumerate(articles):
        stt = art.grid_stt or (stt_start + offset)
        computed_max = max(computed_max, stt)
        if art.txt_path:
            saved += 1
        if _has_keywords(art):
            with_kw += 1
        else:
            missing_kw.append(stt)
        if _has_real_abstract(art):
            with_abs += 1
        else:
            missing_abs.append(stt)
        if _is_miss_article(art):
            miss.append(stt)

    if miss_stt is not None:
        miss = sorted(set(miss) | set(miss_stt))
    skipped = list(skipped_before_from or [])
    if skipped:
        computed_max = max(computed_max, max(skipped))

    return KeywordStats(
        filename=filename,
        keyword=keyword,
        field=field or "",
        total=total or len(articles),
        saved=saved,
        with_keywords=with_kw,
        with_abstract=with_abs,
        missing_keywords=missing_kw,
        missing_abstract=missing_abs,
        miss=miss,
        from_year=from_year,
        skipped_before_from=skipped,
        max_stt=computed_max,
        output_dir=output_dir,
        stopped_reason=stopped_reason,
    )


def write_summary_txt(
    stats: KeywordStats,
    *,
    folder: Path | str,
    max_stt: int | None = None,
) -> Path:
    """Ghi ``[STT_max] Tong_ket.txt`` — thông số response bằng tiếng Việt."""
    folder_path = Path(folder)
    folder_path.mkdir(parents=True, exist_ok=True)
    stt = max_stt or stats.max_stt or stats.saved or 0
    path = folder_path / f"[{stt}] Tong_ket.txt"

    def _fmt_stt(vals: list[int]) -> str:
        if not vals:
            return "(không có)"
        return ", ".join(str(v) for v in vals)

    lines = [
        "TỔNG KẾT XUẤT CNKI",
        "=" * 40,
        f"Nhóm (filename): {stats.filename}",
        f"Từ khóa: {stats.keyword}",
        f"Trường tìm: {stats.field or '(mặc định)'}",
        f"Tổng trên CNKI: {stats.total}",
        f"Số file đã ghi: {stats.saved}",
        f"STT lớn nhất (lưới): {stt}",
        f"Có Keywords: {stats.with_keywords}",
        f"Có Abstract: {stats.with_abstract}",
        f"Thiếu Keywords (STT): {_fmt_stt(stats.missing_keywords)}",
        f"Thiếu Abstract (STT): {_fmt_stt(stats.missing_abstract)}",
        f"Miss khớp export/detail (STT): {_fmt_stt(stats.miss)}",
        (
            f"Lọc từ năm: {stats.from_year}"
            if stats.from_year is not None
            else "Lọc từ năm: (không lọc)"
        ),
        f"Bỏ vì trước mốc lọc (STT): {_fmt_stt(stats.skipped_before_from)}",
        f"Thư mục: {stats.output_dir or str(folder_path.resolve())}",
        f"Lý do dừng: {stats.stopped_reason or '(không)'}",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Wrote summary %s", path)
    return path


def write_master_summary_txt(
    results: list[KeywordStats],
    *,
    output_root: Path | str = DEFAULT_OUTPUT_ROOT,
    source: str = "export",
) -> Path:
    """
    Ghi ``download/Tong_ket_tong_hop.txt`` — tổng hợp mọi keyword:
    folder / từ khóa / lấy được bao nhiêu trên tổng lưới CNKI.
    """
    root = Path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / MASTER_SUMMARY_NAME

    sum_total = sum(r.total for r in results)
    sum_grid = sum(r.max_stt for r in results)
    sum_saved = sum(r.saved for r in results)

    lines: list[str] = [
        "TỔNG KẾT TỔNG HỢP CNKI",
        "=" * 60,
        f"Nguồn: {source}",
        f"Thời điểm: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Số từ khóa: {len(results)}",
        f"Tổng lưới CNKI (cộng các keyword): {sum_total}",
        f"Tổng đã lấy trên lưới (STT max, cộng): {sum_grid}",
        f"Tổng file đã ghi: {sum_saved}",
        "",
        "Chi tiết theo từ khóa",
        "-" * 60,
    ]

    for i, r in enumerate(results, start=1):
        grid_got = r.max_stt
        grid_total = r.total
        if grid_total > 0:
            ratio = f"{grid_got}/{grid_total}"
            note = (
                " (CNKI còn bài nhưng lưới không đi thêm được)"
                if grid_got < grid_total
                else ""
            )
        else:
            ratio = f"{grid_got}/0"
            note = ""
        folder = r.output_dir or str(
            (root / sanitize_path_part(r.filename, fallback="group")
             / sanitize_path_part(r.keyword, fallback="keyword")).resolve()
        )
        year_line = (
            f"from_year={r.from_year}"
            if r.from_year is not None
            else "from_year=(không lọc)"
        )
        lines.extend(
            [
                f"{i}. [{r.filename}] / {r.keyword}",
                f"   Trường: {r.field or '(mặc định)'} | {year_line}",
                f"   Lấy trên lưới: {ratio}{note}",
                f"   File đã ghi: {r.saved}",
                f"   Bỏ trước mốc lọc: {len(r.skipped_before_from)}",
                f"   Miss: {len(r.miss)}",
                f"   Lý do dừng: {r.stopped_reason or '(không)'}",
                f"   Thư mục: {folder}",
                "",
            ]
        )

    path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Wrote master summary %s", path)
    return path


def sanitize_path_part(name: str, *, fallback: str = "untitled") -> str:
    text = WHITESPACE_RE.sub(" ", (name or "").strip())
    text = INVALID_PATH_RE.sub("_", text)
    text = text.strip(" .")
    if not text:
        text = fallback
    return text[:MAX_TITLE_LEN]


def article_dedupe_key(dbcode: str, cnki_filename: str) -> str:
    """Key ổn định để bỏ qua fetch/ghi trùng."""
    db = (dbcode or "").strip().upper()
    fn = (cnki_filename or "").strip()
    if not fn:
        return ""
    return f"{db}:{fn}" if db else fn


def nolink_dedupe_key(title: str, author: str = "") -> str:
    """Key cho bài không có dbcode/filename/url (sách href rỗng)."""
    t = WHITESPACE_RE.sub(" ", (title or "").strip()).lower()
    a = WHITESPACE_RE.sub(" ", (author or "").strip()).lower()
    if not t:
        return ""
    return f"nolink:{t}|{a}"


def title_dedupe_key(title: str) -> str:
    """Key phụ theo title — sách thường đổi key (nolink ↔ pykm)."""
    t = WHITESPACE_RE.sub(" ", (title or "").strip()).lower()
    if not t:
        return ""
    return f"title:{t}"


def _pykm_from_url(url: str) -> str:
    if not url or "pykm=" not in url.lower():
        return ""
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:  # noqa: BLE001
        return ""
    return (qs.get("pykm") or qs.get("PYKM") or [""])[0].strip()


def article_all_dedupe_keys(article: ArticleItem) -> list[str]:
    """
    Mọi key nhận diện cùng một bài (primary + alias).

    Sách: URL có ``pykm=`` nhưng file cũ từng index bằng ``nolink:title|author``
    → cần cả hai để khỏi ghi ``_2``.
    """
    keys: list[str] = []
    seen: set[str] = set()

    def _add(key: str) -> None:
        if key and key not in seen:
            seen.add(key)
            keys.append(key)

    _add(article_dedupe_key(article.dbcode, article.cnki_filename))
    pykm = _pykm_from_url(article.url)
    if pykm:
        _add(article_dedupe_key("", pykm))
    url = (article.url or "").strip()
    if url.lower().startswith("http"):
        _add(url)
    _add(nolink_dedupe_key(article.title, article.author))
    _add(title_dedupe_key(article.title))
    return keys


def display_title(article: ArticleItem | str) -> str:
    """Tiêu đề hiển thị / tên file — trống → ``Không có tiêu đề``."""
    if isinstance(article, str):
        text = article.strip()
    else:
        text = (article.title or "").strip() or (article.cnki_filename or "").strip()
    return text or EMPTY_TITLE


def article_txt_content(article: ArticleItem, *, stt: int | None = None) -> str:
    url_line = (article.url or "").strip() or NO_LINK_NOTE
    lines: list[str] = []
    if stt is not None and stt > 0:
        lines.append(f"STT: {stt}")
    lines.extend(
        [
            f"Title: {display_title(article)}",
            f"Author: {article.author}",
            f"Affiliation: {article.affiliation}",
            f"Keywords: {article.keywords}",
            f"Database: {article.resource_type}",
        ]
    )
    if (article.pub_date or "").strip():
        lines.append(f"PubDate: {article.pub_date.strip()}")
    # Ghi id ổn định để lần sau load đúng key (books = pykm, journals = dbcode/filename)
    cnki_id = (article.cnki_filename or "").strip() or _pykm_from_url(article.url)
    dbcode = (article.dbcode or "").strip()
    if dbcode:
        lines.append(f"DBCode: {dbcode}")
    if cnki_id:
        lines.append(f"Filename: {cnki_id}")
    lines.extend(
        [
            f"URL: {url_line}",
            "",
            "Abstract:",
            article.abstract or "",
            "",
        ]
    )
    return "\n".join(lines)


def _db_filename_from_url(url: str) -> tuple[str, str]:
    if not url:
        return "", ""
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:  # noqa: BLE001
        return "", ""
    dbcode = (qs.get("dbcode") or qs.get("DBCode") or [""])[0].strip()
    filename = (qs.get("filename") or qs.get("FileName") or [""])[0].strip()
    if not filename:
        filename = (qs.get("pykm") or qs.get("PYKM") or [""])[0].strip()
    return dbcode, filename


def parse_article_from_txt(path: Path) -> ArticleItem | None:
    """Đọc lại bài từ file txt đã ghi."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None

    fields: dict[str, str] = {
        "title": "",
        "author": "",
        "affiliation": "",
        "keywords": "",
        "url": "",
        "abstract": "",
        "resource_type": "",
        "dbcode": "",
        "cnki_filename": "",
    }
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        lower = line.lower()
        if lower.startswith("title:"):
            fields["title"] = line.split(":", 1)[1].strip()
        elif lower.startswith("author:"):
            fields["author"] = line.split(":", 1)[1].strip()
        elif lower.startswith("affiliation:"):
            fields["affiliation"] = line.split(":", 1)[1].strip()
        elif lower.startswith("keywords:"):
            fields["keywords"] = line.split(":", 1)[1].strip()
        elif lower.startswith("database:"):
            fields["resource_type"] = line.split(":", 1)[1].strip()
        elif lower.startswith("dbcode:"):
            fields["dbcode"] = line.split(":", 1)[1].strip()
        elif lower.startswith("filename:"):
            fields["cnki_filename"] = line.split(":", 1)[1].strip()
        elif lower.startswith("url:"):
            url_val = line.split(":", 1)[1].strip()
            # Dòng ghi chú không phải URL thật
            if url_val and not url_val.lower().startswith("http"):
                url_val = ""
            fields["url"] = url_val
        elif lower.startswith("abstract:"):
            abstract_lines = lines[i + 1 :]
            # Bỏ dòng trống đầu
            while abstract_lines and not abstract_lines[0].strip():
                abstract_lines = abstract_lines[1:]
            fields["abstract"] = "\n".join(abstract_lines).rstrip()
            break
        i += 1

    if not (fields["title"] or fields["abstract"] or fields["url"]):
        return None

    url_db, url_fn = _db_filename_from_url(fields["url"])
    dbcode = fields["dbcode"] or url_db
    cnki_filename = fields["cnki_filename"] or url_fn
    abstract = fields["abstract"]
    # File chỉ có metadata grid (detail fail) → không skip khi crawl lại
    detail_ok = DETAIL_FAIL_MARKER not in abstract
    return ArticleItem(
        url=fields["url"],
        title=fields["title"],
        author=fields["author"],
        affiliation=fields["affiliation"],
        keywords=fields["keywords"],
        abstract=abstract,
        dbcode=dbcode,
        cnki_filename=cnki_filename,
        resource_type=fields["resource_type"],
        translated=False,
        detail_ok=detail_ok,
        txt_path=str(path.resolve()),
    )


def keyword_output_dir(
    filename: str,
    keyword: str,
    output_root: Path | str = DEFAULT_OUTPUT_ROOT,
) -> Path:
    root = Path(output_root)
    return root / sanitize_path_part(filename, fallback="group") / sanitize_path_part(
        keyword,
        fallback="keyword",
    )


def _load_index_file(folder: Path) -> dict[str, str]:
    index_path = folder / INDEX_NAME
    if not index_path.is_file():
        return {}
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in data.items():
        if isinstance(key, str) and isinstance(value, str) and key and value:
            out[key] = value
    return out


def _save_index_file(folder: Path, index: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    index_path = folder / INDEX_NAME
    index_path.write_text(
        json.dumps(index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _index_put_aliases(
    index: dict[str, str],
    article: ArticleItem,
    path: Path | str,
) -> None:
    resolved = str(Path(path).resolve())
    for key in article_all_dedupe_keys(article):
        index[key] = resolved


def lookup_saved_article(
    store: dict[str, ArticleItem],
    article: ArticleItem,
) -> ArticleItem | None:
    """Tìm bài đã lưu theo bất kỳ alias key nào (pykm / nolink / title)."""
    for key in article_all_dedupe_keys(article):
        hit = store.get(key)
        if hit is not None and hit.detail_ok:
            return hit
    return None


def load_saved_articles(
    filename: str,
    keyword: str,
    output_root: Path | str = DEFAULT_OUTPUT_ROOT,
) -> dict[str, ArticleItem]:
    """
    Map key → ArticleItem đã lưu trên disk.

    Đăng ký đủ alias (pykm / nolink / title) để sách không bị coi là bài mới.
    """
    folder = keyword_output_dir(filename, keyword, output_root)
    saved: dict[str, ArticleItem] = {}
    if not folder.is_dir():
        return saved

    index = _load_index_file(folder)
    seen_paths: set[str] = set()

    def _register(article: ArticleItem, path: Path) -> None:
        resolved = str(path.resolve())
        if resolved in seen_paths:
            # Vẫn gắn thêm alias key nếu thiếu
            for key in article_all_dedupe_keys(article):
                saved.setdefault(key, article)
                index[key] = resolved
            return
        seen_paths.add(resolved)
        for key in article_all_dedupe_keys(article):
            saved[key] = article
            index[key] = resolved

    for key, rel_or_abs in list(index.items()):
        path = Path(rel_or_abs)
        if not path.is_file():
            path = folder / rel_or_abs
        if not path.is_file():
            continue
        # Bỏ file trùng ``_2`` khi đã có bản gốc cùng STT+title
        if path.stem.endswith("_2") or re.search(r"_\d+$", path.stem.split("] ", 1)[-1]):
            # vẫn load — cleanup riêng; index sẽ ưu tiên bản không _N nếu scan sau
            pass
        article = parse_article_from_txt(path)
        if article is None:
            continue
        _register(article, path)

    # Scan txt chưa nằm trong index (lần chạy cũ)
    for path in folder.glob("*.txt"):
        article = parse_article_from_txt(path)
        if article is None:
            continue
        # Ưu tiên file không có hậu tố _N khi trùng title
        name = path.name
        if re.search(r"\] .+_\d+\.txt$", name):
            base_guess = re.sub(r"_\d+(\.txt)$", r"\1", name)
            if (folder / base_guess).is_file():
                continue
        _register(article, path)

    if index:
        _save_index_file(folder, index)
    return saved


def unique_txt_path(folder: Path, title: str, *, index: int) -> Path:
    """Tên file: ``[1] Title.txt``, ``[2] Title.txt``, ..."""
    safe_title = sanitize_path_part(title, fallback=EMPTY_TITLE)
    base = f"[{index}] {safe_title}"
    candidate = folder / f"{base}.txt"
    if not candidate.exists():
        return candidate
    for i in range(2, 10_000):
        alt = folder / f"{base}_{i}.txt"
        if not alt.exists():
            return alt
    from time import time_ns

    return folder / f"{base}_{time_ns()}.txt"


def save_one_article_txt(
    article: ArticleItem,
    *,
    filename: str,
    keyword: str,
    index: int,
    output_root: Path | str = DEFAULT_OUTPUT_ROOT,
) -> ArticleItem:
    """
    Ghi **ngay** 1 bài ra disk (chỉ khi ``detail_ok``).

    Luôn gắn đúng slot ``[STT]`` (khớp thứ tự grid web). Trùng nội dung
    với bài khác → vẫn tạo/giữ file riêng theo STT; chỉ skip HTTP ở tầng detail.
    """
    if not article.detail_ok:
        return article

    folder = keyword_output_dir(filename, keyword, output_root)
    folder.mkdir(parents=True, exist_ok=True)
    index_map = _load_index_file(folder)

    title = display_title(article)
    safe_title = sanitize_path_part(title, fallback=EMPTY_TITLE)
    target = folder / f"[{index}] {safe_title}.txt"

    # [CACHE TẮT] Bỏ comment 2 khối dưới để tái sử dụng file txt đã có (không ghi đè)
    # if article.txt_path:
    #     try:
    #         if (
    #             Path(article.txt_path).resolve() == target.resolve()
    #             and target.is_file()
    #         ):
    #             _index_put_aliases(index_map, article, target)
    #             _save_index_file(folder, index_map)
    #             return article.model_copy(update={"txt_path": str(target.resolve())})
    #     except OSError:
    #         pass
    #
    # # Đã có đúng file [STT] → tái sử dụng, không tạo _2
    # if target.is_file():
    #     resolved = str(target.resolve())
    #     _index_put_aliases(index_map, article, resolved)
    #     _save_index_file(folder, index_map)
    #     return article.model_copy(update={"txt_path": resolved})
    #
    # path = unique_txt_path(folder, title, index=index)

    # [CACHE TẮT] Luôn ghi đè đúng slot [STT] bằng dữ liệu mới
    path = target
    path.write_text(article_txt_content(article, stt=index), encoding="utf-8")
    resolved = str(path.resolve())
    logger.info("Saved txt %s", path)
    _index_put_aliases(index_map, article, resolved)
    _save_index_file(folder, index_map)
    return article.model_copy(update={"txt_path": resolved})


def save_articles_txt(
    articles: list[ArticleItem],
    *,
    filename: str,
    keyword: str,
    output_root: Path | str = DEFAULT_OUTPUT_ROOT,
    from_year: int | None = None,
) -> tuple[list[ArticleItem], Path]:
    """
    Lưu bài ``detail_ok``; nếu có ``from_year`` thì chỉ giữ pub_date ≥ năm đó.

    ``index`` = ``grid_stt`` (STT lưới, không đánh lại 1..n).
    """
    from app.services.cnki_parse import is_saveable_pub_date

    folder = keyword_output_dir(filename, keyword, output_root)
    updated: list[ArticleItem] = []
    for idx, article in enumerate(articles, start=1):
        stt = article.grid_stt or idx
        if article.grid_stt != stt:
            article = article.model_copy(update={"grid_stt": stt})
        if not article.detail_ok:
            updated.append(article)
            continue
        if not is_saveable_pub_date(article.pub_date, from_year=from_year):
            updated.append(article.model_copy(update={"txt_path": ""}))
            continue
        updated.append(
            save_one_article_txt(
                article,
                filename=filename,
                keyword=keyword,
                index=stt,
                output_root=output_root,
            )
        )
    return updated, folder.resolve()
