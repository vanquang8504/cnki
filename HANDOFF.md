# Handoff — crawl-cnki

Ngày: 2026-12-04  
Dự án: `D:\myProject\crawl-v2\crawl-cnki`  
Tham chiếu pattern: `D:\myProject\crawl-v2\crawl-tu-lieu-van-kien-dang`

## Mục tiêu hiện tại

Crawl CNKI Oversea (`https://oversea.cnki.net/kns8s/brief/grid`), phân trang bằng `turnpage` (`#hidTurnPage`) → chỉ lấy **URL**; rồi GET từng trang detail → title / author / affiliation / keywords / abstract.

**Đã làm:** folder `download/<filename>/<keyword>/<title>.txt` (title/author/affiliation/keywords/url/abstract).

**Chưa làm:** ghi Excel, download PDF/HTML.

## Chạy local

```powershell
cd D:\myProject\crawl-v2\crawl-cnki
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --reload --port 8000
```

- Docs: `http://127.0.0.1:8000/docs`
- Health: `GET /health`
- Crawl: `POST /api/crawl`

## Request body

```json
{
  "url": "https://oversea.cnki.net/kns8s/brief/grid",
  "cookie": "paste cookie từ browser DevTools",
  "search": [
    {
      "filename": "Phương pháp nghiên cứu",
      "keyword": ["政治学研究方法"]
    }
  ],
  "pageNum": 1,
  "pageSize": 100,
  "language": "en",
  "max_pages": 1,
  "fetch_detail": true,
  "translate": false
}
```

| Field | Ý nghĩa |
|--------|---------|
| `cookie` | **Bắt buộc**. Session CNKI (có captcha/WAF). Copy từ browser khi đang search được. |
| `filename` | Nhóm logic (sau này = folder cha). Hiện chỉ trả trong JSON. |
| `keyword[]` | Từ khóa search; mỗi keyword crawl riêng. |
| `pageNum` | Trang bắt đầu. |
| `pageSize` | Size trang (thường 100). |
| `language` | `cn` \| `en` — **chỉ đổi UI** (Total/Journals, link `language=EN`). |
| `max_pages` | Giới hạn số trang / keyword để test. `null` = lấy đến hết. |
| `fetch_detail` | Mặc định `true`. GET từng URL detail. Delay giữa request **random 0.3–1s** (không cấu hình). |
| `translate` | Mặc định `false`. `true` = dịch title/keywords/abstract qua Oversea MT khi còn tiếng Trung. |

## Response (rút gọn)

```json
{
  "success": true,
  "message": "Đã lấy 100 bài từ 1 keyword",
  "count": 100,
  "results": [
    {
      "filename": "...",
      "keyword": "...",
      "total": 410,
      "page_from": 1,
      "page_to": 1,
      "articles": [
        {
          "url": "https://oversea.cnki.net/kcms2/article/abstract?...",
          "title": "...",
          "author": "廖冲绪;李仁君",
          "affiliation": "四川省社会科学院;四川省社会科学院哲学研究所",
          "keywords": "practical political science;political reality;...",
          "abstract": "...",
          "dbcode": "CJFQ",
          "cnki_filename": "DXPY202604006",
          "translated": false,
          "detail_ok": true,
          "txt_path": "D:\\...\\download\\...\\title.txt"
        }
      ],
      "stopped_reason": "max_pages"
    }
  ]
}
```

`stopped_reason` thường gặp: `completed`, `max_pages`, `no_turnpage`, `captcha_or_blocked`, `empty_response:...`, `empty_page`, `max_pages+detail_empty_xN`, `max_pages+detail_captcha_or_blocked`.

**Detail fail:** 「未找到相关数据」= rate-limit / token `v=` hết hạn.
- Grid lấy sẵn `data-dbname` + `data-filename` → fetch bằng `detail.aspx` ổn định (không dùng `kcms2?v=`).
- Retry tới 3 lần + backoff; delay 1–2s giữa bài; cooldown 12s mỗi 5 fail liên tiếp rồi tiếp tục.
- **Dedupe:** key `dbcode:filename` — đã có file trong `download/...` (`.cnki_index.json` + scan txt) hoặc đã fetch trong cùng request → **không gọi CNKI lại**.
- **Incremental save:** mỗi bài `detail_ok` ghi txt **ngay** (cancel giữa chừng vẫn giữ bài đã lấy).

## Cấu trúc code

```
app/
  main.py                 # FastAPI + Utf8JSONResponse
  api/routes/crawl.py     # POST /api/crawl
  schemas/search.py       # CrawlRequest / CrawlResponse
  services/
    cnki_query.py         # QueryJson + form body
    cnki_parse.py         # Parse #gridTable, hidTurnPage, total
    cnki_detail_parse.py  # Parse abstract: title/author/affiliation/keywords
    cnki_translate.py     # Oversea MT: t.oversea.cnki.net/wanproxy/maas/v1/content
    cnki_crawl.py         # Session cookie + loop turnpage + detail GET + save txt
    txt_export.py         # download/<filename>/<keyword>/<title>.txt
tests/sample_grid.html
tests/sample_detail.html
requirements.txt
README.md
```

## Link & ngôn ngữ (quan trọng)

1. **`v=` trên `/kcms2/article/abstract` gắn session/search** — hết hạn rất nhanh (sau ~4–5 GET). Grid có `a.icon-collect[data-dbname][data-filename]` → API **build sẵn** URL ổn định trước khi fetch detail:
   `https://oversea.cnki.net/kcms/detail/detail.aspx?dbcode=...&filename=...&uniplatform=OVERSEA&language=EN`
   (vẫn cần cookie CNKI hợp lệ để mở).
2. **UI EN ≠ HTML EN**: Oversea MT trên browser gọi  
   `POST https://t.oversea.cnki.net/wanproxy/maas/v1/content`  
   body `{"type":0,"query":[{"id":"TI","words":"..."}]}` (cookie session).  
   GET HTML chỉ nhận **bản gốc**. Bật `translate=true` → cùng API đó. Response có `translated`.

## Bài học kỹ thuật (quan trọng — đừng phá)

1. **Body phải `x-www-form-urlencoded`**, `QueryJson` là **chuỗi JSON**, không nest object / không raw JSON body.
2. **Không gửi field form `Expands=""`** → CNKI trả **body 0 byte**.
3. **QueryJson shape browser** (TOPRANK + `input[data-tipid=gradetxt-1]`), Classid `R0DPFOXP`, KuaKuCode dạng `ON8XK5WL,...`.
4. **`language=en` KHÔNG đổi `SearchType=2` / `Rlang=ENGLISH`** → lỗi “检索模型参数错误” / no-content.  
   EN UI vẫn dùng `SearchType: 1`, `Rlang: "CHINESE"`, chỉ đổi label Subject + form `language=en` + Referer `advsearch?language=en`.
5. **Phân trang:** lấy `turnpage` từ `#hidTurnPage` rồi gửi lại; chỉ tăng `pageNum` không có turnpage → captcha.
6. **Encoding:** decode HTML bằng UTF-8 từ `resp.content`; response API `charset=utf-8`. Title có watermark `.hrc` + zero-width → đã strip trong parse.
7. Cookie mẫu trước đây có `OVERSEAdrlang=Chinese` — vẫn crawl được với `language=en` nếu QueryJson đúng như trên.

## Đã verify

- `language=cn`, `max_pages=1`, keyword `政治学研究方法` → ~100 bài, total ~410.
- `language=en` → UI Journals/Total, URL `language=EN`, title sạch (bỏ watermark).

## Việc tiếp theo (gợi ý)

1. Bỏ / nới `max_pages` để crawl full + xử lý captcha khi hết turnpage.
2. Ghi Excel (pattern từ `crawl-tu-lieu-van-kien-dang`) — cột title/author/affiliation/keywords/abstract + path txt.
3. (Sau) download PDF/CAJ/HTML từ link `#pdfDown` / `#cajDown` trên trang detail.
4. Cookie refresh / hướng dẫn user paste cookie mới khi `empty_response` / `detail_ok=false`.

## Prompt mở chat mới (copy)

```
Tiếp tục dự án D:\myProject\crawl-v2\crawl-cnki.
Đọc HANDOFF.md trong repo đó trước.
Hiện API POST /api/crawl đã trả JSON link bài từ CNKI grid (cookie + turnpage).
Chưa làm Excel/folder. Làm tiếp: <mô tả việc cần làm>.
```
