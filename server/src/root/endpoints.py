from fastapi.responses import RedirectResponse

from src.config import settings
from src.routing import APIRouter

router = APIRouter(include_in_schema=False)


@router.api_route("/", methods=["GET", "HEAD"])
async def redirect_to_client() -> RedirectResponse:
    return RedirectResponse(settings.PANEL_URL, status_code=302)
