from pydantic import BaseModel, Field, field_validator


class SearchGroup(BaseModel):
    filename: str = Field(..., description="Tên nhóm / folder logic")
    keyword: list[str] = Field(
        ...,
        min_length=1,
        description="Danh sách từ khóa tìm kiếm",
    )
    field: str = Field(
        default="SU",
        description=(
            "Trường tìm CNKI (dropdown browser): "
            "SU | subject | 主题 = Subject; "
            "LY | source | literature_sources | 文献来源 = Literature Sources."
        ),
    )
    from_year: int | None = Field(
        default=None,
        ge=1000,
        le=2100,
        description=(
            "Chỉ lưu bài có năm xuất bản ≥ from_year (mốc 01/01/năm đó). "
            "null / bỏ trống = không lọc theo năm."
        ),
    )

    @field_validator("filename")
    @classmethod
    def normalize_filename(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("filename không được để trống")
        return name

    @field_validator("keyword")
    @classmethod
    def normalize_keywords(cls, value: list[str]) -> list[str]:
        cleaned = [k.strip() for k in value if k and k.strip()]
        if not cleaned:
            raise ValueError("keyword phải có ít nhất 1 giá trị")
        return cleaned

    @field_validator("field")
    @classmethod
    def normalize_field(cls, value: str) -> str:
        text = (value or "SU").strip()
        return text or "SU"


class CrawlRequest(BaseModel):
    url: str = Field(
        default="https://oversea.cnki.net/kns8s/brief/grid",
        description="Endpoint grid CNKI",
    )
    cookie: str = Field(
        ...,
        description=(
            "Cookie copy từ browser (bắt buộc vì CNKI có captcha/WAF). "
            "Được dán thô — server tự escape Ecp_LoginStuts={...}."
        ),
    )
    search: list[SearchGroup] = Field(..., min_length=1)
    pageNum: int = Field(default=1, ge=1, description="Trang bắt đầu")
    pageSize: int = Field(default=100, ge=1, le=100)
    language: str = Field(
        default="cn",
        description=(
            "cn | en — chỉ đổi UI (Total/Journals...). "
            "Nội dung bài vẫn tiếng Trung; QueryJson luôn SearchType=1."
        ),
    )
    max_pages: int | None = Field(
        default=None,
        ge=1,
        description="Giới hạn số trang mỗi keyword (None = lấy đến hết)",
    )
    fetch_detail: bool = Field(
        default=True,
        description=(
            "Sau khi có link grid, GET từng trang detail để lấy "
            "title/author/affiliation/keywords/abstract. "
            "Delay giữa các request detail random 0.3–1s (không cấu hình)."
        ),
    )
    translate: bool = Field(
        default=False,
        description=(
            "true = dịch title/keywords/abstract sang EN "
            "(CNKI 学术翻译) khi nội dung còn tiếng Trung. "
            "false = giữ bản gốc server trả về."
        ),
    )

    @field_validator("cookie")
    @classmethod
    def normalize_cookie(cls, value: str) -> str:
        cookie = value.strip()
        if not cookie:
            raise ValueError("cookie không được để trống")
        return cookie

    @field_validator("url")
    @classmethod
    def normalize_url(cls, value: str) -> str:
        url = value.strip()
        if not url:
            raise ValueError("url không được để trống")
        return url


class ArticleItem(BaseModel):
    url: str = ""
    # href gốc trên grid (thường kcms2?v=token) — fallback khi URL ổn định lỗi
    grid_url: str = ""
    title: str = ""
    author: str = ""
    affiliation: str = ""
    keywords: str = ""
    abstract: str = ""
    dbcode: str = ""
    cnki_filename: str = ""
    # Journals | Books | Dissertations | ... (từ cột Database trên grid)
    resource_type: str = ""
    # Token mã hóa từ input.cbItem — dùng cho /dm8/api/ShowExport
    export_id: str = ""
    # Ngày xuất bản từ grid (td.date) hoặc NoteExpress {Year}
    pub_date: str = ""
    # STT trên lưới CNKI (ô seq) — không đổi khi lọc năm
    grid_stt: int = 0
    translated: bool = False
    detail_ok: bool = False
    txt_path: str = ""


class KeywordStats(BaseModel):
    """Tóm tắt 1 keyword — không trả list bài đầy đủ."""

    filename: str
    keyword: str
    field: str = ""
    total: int = 0
    saved: int = 0
    with_keywords: int = 0
    with_abstract: int = 0
    missing_keywords: list[int] = Field(
        default_factory=list,
        description="STT file thiếu Keywords",
    )
    missing_abstract: list[int] = Field(
        default_factory=list,
        description="STT file thiếu Abstract thật",
    )
    miss: list[int] = Field(
        default_factory=list,
        description="STT miss (export không khớp / detail fail)",
    )
    from_year: int | None = Field(
        default=None,
        description="Mốc lọc năm đã áp dụng (từ search[].from_year)",
    )
    skipped_before_from: list[int] = Field(
        default_factory=list,
        description="STT bỏ vì pub_date < from_year-01-01",
    )
    max_stt: int = 0
    output_dir: str = ""
    stopped_reason: str | None = None


class CrawlResponse(BaseModel):
    success: bool
    message: str
    count: int = 0
    saved_count: int = 0
    results: list[KeywordStats] = []


class ExportRequest(BaseModel):
    """Grid lấy ``cbItem`` → gọi ``/dm8/api/ShowExport`` (NoteExpress)."""

    url: str = Field(
        default="https://oversea.cnki.net/kns8s/brief/grid",
        description="Endpoint grid CNKI",
    )
    export_url: str = Field(
        default="https://oversea.cnki.net/dm8/api/ShowExport",
        description="Endpoint export CNKI dm8",
    )
    cookie: str = Field(
        ...,
        description=(
            "Cookie đăng nhập (cần LID / Ecp_LoginStuts). "
            "Được dán thô — server tự escape Ecp_LoginStuts={...}."
        ),
    )
    search: list[SearchGroup] = Field(..., min_length=1)
    pageNum: int = Field(default=1, ge=1, description="Trang grid bắt đầu")
    pageSize: int = Field(
        default=50,
        ge=1,
        le=100,
        description="pageSize khi gọi grid",
    )
    language: str = Field(
        default="cn",
        description="cn | en — UI grid / QueryJson",
    )
    max_pages: int | None = Field(
        default=None,
        ge=1,
        description="Giới hạn số trang grid mỗi keyword (None = đến hết)",
    )
    export_page_size: int = Field(
        default=50,
        ge=1,
        le=50,
        description="PageSize ShowExport (CNKI thực tế tối đa ~50)",
    )
    display_mode: str = Field(
        default="NoteExpress",
        description="DisplayMode ShowExport (NoteExpress | EndNote | …)",
    )

    @field_validator("cookie")
    @classmethod
    def normalize_cookie(cls, value: str) -> str:
        cookie = value.strip()
        if not cookie:
            raise ValueError("cookie không được để trống")
        return cookie


class ExportResponse(BaseModel):
    success: bool
    message: str
    count: int = 0
    saved_count: int = 0
    results: list[KeywordStats] = []
