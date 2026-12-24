from fastapi import Depends

from src.balance_migration.service import balance_migration
from src.enums import Currency
from src.openapi import APITag, error_responses
from src.postgres import AsyncSession, get_db_session
from src.routing import APIRouter
from src.user import auth
from src.user.schemas import BaseUser, UserRead

router = APIRouter(
    prefix="/users", tags=["users", APITag.public], responses=error_responses(401, 429)
)


@router.get(
    "/me",
    response_model=UserRead,
    summary="Get Me",
    description="`balanceCurrency` is `ton` (GRAM) before cutover and `usdt` afterwards. Service fees are deducted from owedBalance first. The purchase price, network fee and any remaining service fee are deducted from balance. Restorations are internal credits, not deposits.",
)
async def get_api_user_me(
    auth_subject: auth.UserRead, session: AsyncSession = Depends(get_db_session)
) -> UserRead:
    user = auth_subject.subject
    migrated = await balance_migration.is_migrated(session)
    return UserRead(
        **BaseUser.model_validate(user).model_dump(),
        balance=float(user.balance),
        balance_currency=Currency.usdt if migrated else Currency.ton,
        owed_balance=float(user.owed_balance),
    )
