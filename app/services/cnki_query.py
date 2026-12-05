"""Build CNKI QueryJson / form body for /kns8s/brief/grid."""

from __future__ import annotations

import json
from typing import Any

# Browser Oversea dùng chung Classid + KuaKuCode kiểu này.
# language=en chỉ đổi UI (Total/Journals/...), QueryJson vẫn SearchType=1 + Rlang=CHINESE.
PRODUCTS_EN_UI = (
    "CJFQ,CAPJ,ZHYX,CJTL,CDFD,CMFD,CPFD,IPFD,CCND,CCGB,SCSF,SCHF,SCSD,SNAD,CCJD,CJFN"
)
KUAKU_CODE = (
    "ON8XK5WL,B7ZYGRCM,BT8YKI4I,TBRPZP83,I8IOAWAD,HT3U9UVL,BHWTLLXZ,SZU0GLDC,IAF5Y951"
)

# Map alias → (Field, Operator, title_cn, title_en)
SEARCH_FIELD_MAP: dict[str, tuple[str, str, str, str]] = {
    "SU": ("SU", "TOPRANK", "主题", "Subject"),
    "SUBJECT": ("SU", "TOPRANK", "主题", "Subject"),
    "主题": ("SU", "TOPRANK", "主题", "Subject"),
    "LY": ("LY", "DEFAULT", "文献来源", "Literature Sources"),
    "SOURCE": ("LY", "DEFAULT", "文献来源", "Literature Sources"),
    "LITERATURE_SOURCES": ("LY", "DEFAULT", "文献来源", "Literature Sources"),
    "文献来源": ("LY", "DEFAULT", "文献来源", "Literature Sources"),
}


def normalize_search_field(field: str | None) -> str:
    """Trả về mã Field CNKI: ``SU`` hoặc ``LY`` (mặc định SU)."""
    raw = (field or "SU").strip()
    if not raw:
        return "SU"
    key = raw.upper().replace(" ", "_")
    # Giữ nguyên key tiếng Trung
    if raw in SEARCH_FIELD_MAP:
        return SEARCH_FIELD_MAP[raw][0]
    if key in SEARCH_FIELD_MAP:
        return SEARCH_FIELD_MAP[key][0]
    # Cho phép gửi thẳng mã Field lạ (fallback DEFAULT)
    return raw.upper()


def resolve_search_field(field: str | None, *, language: str = "cn") -> dict[str, str]:
    """Field / Operator / Title khớp dropdown browser."""
    code = normalize_search_field(field)
    is_en = language.lower().startswith("en")
    for f, op, title_cn, title_en in SEARCH_FIELD_MAP.values():
        if f == code:
            return {
                "field": f,
                "operator": op,
                "title": title_en if is_en else title_cn,
            }
    # Field tùy chỉnh
    return {
        "field": code,
        "operator": "DEFAULT",
        "title": code,
    }


def build_query_json(
    keyword: str,
    *,
    language: str = "cn",
    field: str | None = None,
    search_from: int = 1,
) -> dict[str, Any]:
    """
    QueryJson đúng shape browser CNKI Oversea.

    - ``field=SU`` (mặc định): Subject / 主题 + TOPRANK
    - ``field=LY``: Literature Sources / 文献来源 + DEFAULT
    - ``search_from``: 1 = trang đầu; 4 = lật trang (như browser có turnpage)

    Lưu ý: mode en KHÔNG đổi SearchType/Rlang sang ENGLISH — sẽ lỗi
    「检索模型参数错误」 / no-content.
    """
    is_en = language.lower().startswith("en")
    tip_key = "input[data-tipid=gradetxt-1]"
    spec = resolve_search_field(field, language=language)

    return {
        "Platform": "",
        "Resource": "CROSSDB",
        "Classid": "R0DPFOXP",
        "Products": PRODUCTS_EN_UI if is_en else "",
        "QNode": {
            "QGroup": [
                {
                    "Key": "Subject",
                    "Title": "",
                    "Logic": 0,
                    "Items": [],
                    "ChildItems": [
                        {
                            "Key": tip_key,
                            "Title": spec["title"],
                            "Logic": 0,
                            "Items": [
                                {
                                    "Key": tip_key,
                                    "Title": spec["title"],
                                    "Logic": 0,
                                    "Field": spec["field"],
                                    "Operator": spec["operator"],
                                    "Value": keyword,
                                    "Value2": "",
                                    "options": {"tradition": True},
                                    "Vector": None,
                                }
                            ],
                            "ChildItems": [],
                        }
                    ],
                },
                {
                    "Key": "ControlGroup",
                    "Title": "",
                    "Logic": 0,
                    "Items": [],
                    "ChildItems": [],
                },
            ]
        },
        "ExScope": "1",
        "SimpTrad": "1",
        "SearchType": 1,
        "Rlang": "CHINESE",
        "KuaKuCode": KUAKU_CODE,
        "Expands": {},
        "View": "changeDBCh",
        "SearchFrom": search_from,
    }


def build_form_body(
    keyword: str,
    *,
    language: str = "cn",
    page_num: int = 1,
    page_size: int = 100,
    turnpage: str = "",
    bool_search: bool | None = None,
    field: str | None = None,
    sort_field: str | None = None,
    sort_type: str | None = None,
) -> dict[str, str]:
    lang = "en" if language.lower().startswith("en") else "cn"
    # Browser lật trang: SearchFrom=4 + turnpage; trang 1: SearchFrom=1
    search_from = 4 if (turnpage or "").strip() else 1
    query = build_query_json(
        keyword,
        language=lang,
        field=field,
        search_from=search_from,
    )
    # Browser EN thường boolSearch=false; CN = true
    if bool_search is None:
        bool_search = lang == "cn"
    # Mặc định sort Publication Time desc — khớp list web / curl page 2
    sf = "PT" if sort_field is None else sort_field
    st = "desc" if sort_type is None else sort_type

    return {
        "boolSearch": "true" if bool_search else "false",
        "QueryJson": json.dumps(query, ensure_ascii=False, separators=(",", ":")),
        "pageNum": str(page_num),
        "pageSize": str(page_size),
        "sortField": sf,
        "sortType": st,
        "dstyle": "listmode",
        "boolSortSearch": "false",
        "sentenceSearch": "false",
        "productStr": "",
        "aside": "",
        "searchFrom": (
            "search range:ALL;  Dates:Date of Update：All;  "
            if lang == "en"
            else "资源范围：总库"
        ),
        "subject": "",
        "language": lang,
        "uniplatform": "OVERSEA",
        "turnpage": turnpage,
        # Không gửi Expands rỗng ngoài QueryJson — CNKI trả body 0 byte
    }


def referer_for_language(language: str) -> str:
    if language.lower().startswith("en"):
        return "https://oversea.cnki.net/kns8s/advsearch?language=en"
    return "https://oversea.cnki.net/kns8s/advsearch?language=zh"
