from fastapi import APIRouter

from app.schemas.search import ExportRequest, ExportResponse
from app.services.cnki_export import export_all

router = APIRouter(prefix="/api", tags=["export"])


@router.post("/export", response_model=ExportResponse)
def export_cnki(payload: ExportRequest) -> ExportResponse:
    """
    1) Gọi grid ``/kns8s/brief/grid`` — chỉ lấy ``input.cbItem`` (export_id).
    2) POST ``/dm8/api/ShowExport`` với ``FileName`` = các id nối bằng ``,``,
       ``PageSize=50``, ``PageIndex`` từ 1 tăng đến hết.
    3) Parse NoteExpress → ghi ``download/<filename>/<keyword>/[N] Title.txt``.

    Cookie cần đăng nhập (LID / Ecp_LoginStuts).
    """
    return export_all(payload)
