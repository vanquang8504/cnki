from fastapi import APIRouter

from app.schemas.search import CrawlRequest, CrawlResponse
from app.services.cnki_crawl import crawl_all

router = APIRouter(prefix="/api", tags=["crawl"])


@router.post("/crawl", response_model=CrawlResponse, include_in_schema=False)
def crawl_cnki(payload: CrawlRequest) -> CrawlResponse:
    """
    Gọi CNKI `/kns8s/brief/grid`, phân trang bằng `turnpage` (#hidTurnPage),
    rồi (mặc định) GET từng trang detail để lấy title / author / affiliation /
    keywords / abstract. Grid chỉ lấy URL. Mỗi bài ok ghi ngay
    ``download/<filename>/<keyword>/[N] <title>.txt`` (không đợi hết list).

    Cookie bắt buộc (copy từ DevTools browser). Hiện chưa ghi Excel.
    """
    return crawl_all(payload)
