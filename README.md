# CNKI Oversea Export

Xuất metadata bài từ [CNKI Oversea](https://oversea.cnki.net) qua **ShowExport (NoteExpress)**, ghi file `.txt` theo **STT lưới**. Lọc năm tùy chọn qua `search[].from_year`.

API chính: `POST /api/export` (xem Swagger tại `/docs`).

Hướng dẫn dùng API chi tiết: [docs/HUONG_DAN_SU_DUNG.docx](docs/HUONG_DAN_SU_DUNG.docx).

## Yêu cầu

- Python 3.11+ (khuyến nghị)
- Cookie đăng nhập CNKI Oversea (DevTools → Application / Network)

## Cài đặt & chạy trong cmd / powershell

```powershell
cd D:\myProject\crawl-v2\crawl-cnki

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000
```

Mở trên trình duyệt:

- Health: http://127.0.0.1:8000/health
- Swagger UI: http://127.0.0.1:8000/docs

## Kiểm tra nhanh

```powershell
curl http://127.0.0.1:8000/health
```

## Cấu trúc thư mục

```
app/
  api/routes/     # FastAPI routes
  schemas/        # Request / response
  services/       # Grid, ShowExport, parse, ghi txt
download/         # Output (đã gitignore)
docs/             # Hướng dẫn sử dụng
```

## Output

Mỗi lần export ghi vào:

```
download/Tong_ket_tong_hop.txt
download/<filename>/<keyword>/[STT] <Title>.txt
download/<filename>/<keyword>/[STT_max] Tong_ket.txt
```

- `STT` = số thứ tự trên lưới CNKI (không đánh lại 1,2,3…)
- `search[].from_year` (vd `1998`) → chỉ ghi bài ≥ 01/01 năm đó; `null` = không lọc
- File tổng kết từng keyword: thống kê saved / miss / thiếu abstract…
- `download/Tong_ket_tong_hop.txt`: tổng hợp mọi từ khóa — lấy trên lưới `STT_max/total` + file đã ghi

## Lưu ý

- Cookie bắt buộc và dễ hết hạn / dính captcha — copy lại từ browser khi lỗi.
- Có thể dán cookie thô; server tự escape `Ecp_LoginStuts={...}`.
- Muốn lọc năm: set `from_year` trong từng phần tử `search` (ví dụ `1998`).
