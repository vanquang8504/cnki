import logging
import sys

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api.routes.crawl import router as crawl_router
from app.api.routes.export import router as export_router
from app.cookie_json import escape_ecp_login_stuts_in_json_body


def _setup_app_logging() -> None:
    """
    In log INFO của ``app.*`` (Export miss → detail, ShowExport chunk, …).

    Uvicorn chỉ cấu hình logger riêng của nó; không có đoạn này thì logger
    ``app.services.*`` mặc định chỉ in WARNING trở lên.
    """
    app_logger = logging.getLogger("app")
    if app_logger.handlers:  # --reload import lại module → tránh in 2 lần
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = False


_setup_app_logging()

_COOKIE_BODY_PATHS = frozenset({"/api/crawl", "/api/export"})


class Utf8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"


class FixCookieJsonMiddleware:
    """
    Pure ASGI — ``@app.middleware('http')`` / BaseHTTPMiddleware không
    truyền lại body đã sửa, nên JSON vẫn lỗi tại Ecp_LoginStuts.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope.get("method") != "POST" or (scope.get("path") or "") not in (
            _COOKIE_BODY_PATHS
        ):
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in (scope.get("headers") or [])
        }
        if "json" not in headers.get("content-type", "").lower():
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunks.append(message.get("body", b"") or b"")
            if not message.get("more_body"):
                break

        text = b"".join(chunks).decode("utf-8", errors="replace")
        fixed = escape_ecp_login_stuts_in_json_body(text).encode("utf-8")
        sent = False

        async def new_receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": fixed, "more_body": False}
            return {"type": "http.disconnect"}

        await self.app(scope, new_receive, send)


app = FastAPI(
    title="CNKI Oversea Export",
    description=(
        "Xuất metadata bài CNKI Oversea qua ShowExport (NoteExpress) "
        "và ghi file txt theo STT lưới."
    ),
    default_response_class=Utf8JSONResponse,
)
# /api/crawl vẫn chạy được nhưng không hiện trên /docs
app.include_router(crawl_router, include_in_schema=False)
app.include_router(export_router)
app.add_middleware(FixCookieJsonMiddleware)




@app.get("/health")
def health():
    return {"status": "ok"}
