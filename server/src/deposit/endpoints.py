from fastapi import Depends, Query
from ton_core import Address, to_amount

from src.auth.dependencies import AuthorizeWebUser
from src.config import settings
from src.deposit import auth, sorting
from src.deposit.schemas import (
    Deposit,
    DepositOptions,
    DepositTonMemoResponse,
    DepositTonQuote,
    DepositTonRequestMessage,
    DepositUsdtMemoResponse,
    DepositUsdtRequestMessage,
)
from src.deposit.service import USDT_DEPOSIT_TON_AMOUNT
from src.deposit.service import deposit as deposit_service
from src.kit.pagination import ListResource, PaginationParamsQuery
from src.openapi import APITag, error_responses
from src.postgres import AsyncSession, get_db_session
from src.redis import Redis, get_redis
from src.routing import APIRouter

router = APIRouter(
    prefix="/deposits",
    tags=["deposit", APITag.public],
    responses=error_responses(401, 429),
)


@router.get("/options", tags=[APITag.private])
async def deposit_options(auth_subject: AuthorizeWebUser) -> DepositOptions:
    return DepositOptions(
        min_usdt=settings.MIN_USDT_DEPOSIT_AMOUNT,
        min_ton=settings.MIN_TON_DEPOSIT_AMOUNT,
        usdt_gas_ton=float(to_amount(USDT_DEPOSIT_TON_AMOUNT)),
    )


@router.get("/ton/quote", tags=[APITag.private], responses=error_responses(400))
async def quote_ton_deposit(
    auth_subject: AuthorizeWebUser,
    amount: float = Query(gt=0, allow_inf_nan=False),
    redis: Redis = Depends(get_redis),
) -> DepositTonQuote:
    """Estimate the USDT credit after gas without creating a deposit."""
    return await deposit_service.quote_ton(redis, amount)


@router.post("/usdt/tonconnect", tags=[APITag.private])
async def request_usdt_tonconnect(
    auth_subject: AuthorizeWebUser,
    owner: str = Query(pattern=r"^0:[0-9a-fA-F]{64}$"),
    amount: float = Query(gt=0, allow_inf_nan=False),
    session: AsyncSession = Depends(get_db_session),
) -> DepositTonRequestMessage:
    return await deposit_service.create_usdt_tonconnect(
        session=session, user=auth_subject.subject, amount=amount, owner=Address(owner)
    )


@router.post(
    "/ton",
    summary="Request a GRAM deposit",
    description=(
        "Send the returned `amount` (a string in nanoGRAM) and `payload` to `address` once. "
        "Credit is in USDT after verified swap settlement, less estimated gas."
    ),
    responses=error_responses(400),
)
async def request_ton_deposit(
    auth_subject: auth.DepositRequest,
    amount: float = Query(
        ..., description="Amount in GRAM (up to 9 decimals)", gt=0, allow_inf_nan=False
    ),
    session: AsyncSession = Depends(get_db_session),
) -> DepositTonRequestMessage:
    return await deposit_service.create_ton(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/ton/memo",
    summary="Request a GRAM deposit with memo",
    responses=error_responses(400),
    description=(
        "Send the exact `amount` in GRAM once with the returned plain-text `memo`. "
        "Credit is in USDT after verified swap settlement, less estimated gas."
    ),
)
async def request_ton_deposit_via_memo(
    auth_subject: auth.DepositRequest,
    amount: float = Query(
        ..., description="Amount in GRAM (up to 9 decimals)", gt=0, allow_inf_nan=False
    ),
    session: AsyncSession = Depends(get_db_session),
) -> DepositTonMemoResponse:
    return await deposit_service.create_ton_memo(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/usdt",
    summary="Request a USDT deposit",
    responses=error_responses(400),
    description=(
        "USDT on TON only. "
        "Send the returned `payload` once to your own USDT jetton wallet for "
        "`jettonMasterAddress` with `tonAmount` nanoGRAM for gas. "
        "Do not send GRAM directly to `destination`."
    ),
)
async def request_usdt_deposit(
    auth_subject: auth.DepositRequest,
    amount: float = Query(
        ...,
        description="Amount in USDT (truncated to 6 decimals)",
        gt=0,
        allow_inf_nan=False,
    ),
    session: AsyncSession = Depends(get_db_session),
) -> DepositUsdtRequestMessage:
    return await deposit_service.create_usdt(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/usdt/memo",
    summary="Request a USDT deposit with memo",
    responses=error_responses(400),
    description=(
        "Send the exact returned amount of USDT on TON once with the returned "
        "`memo`. Forward a nonzero amount of GRAM for the transfer notification. "
        "Verify `jettonMasterAddress`."
    ),
)
async def request_usdt_deposit_via_memo(
    auth_subject: auth.DepositRequest,
    amount: float = Query(
        ...,
        description="Amount in USDT (truncated to 6 decimals)",
        gt=0,
        allow_inf_nan=False,
    ),
    session: AsyncSession = Depends(get_db_session),
) -> DepositUsdtMemoResponse:
    return await deposit_service.create_usdt_memo(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.get(
    "/",
    summary="Deposits list",
    description=(
        "Requires a dashboard session. API tokens receive 401. Pending deposits are "
        "omitted. `amount` is in the original `currency` (`ton` means GRAM). While a GRAM deposit is "
        "`converting`, wait for settlement; do not send it again. `creditedAmount` "
        "is the USDT credited after fees, or null before settlement and for legacy "
        "GRAM credits."
    ),
)
async def list_deposits(
    auth_subject: AuthorizeWebUser,
    pagination: PaginationParamsQuery,
    sorting: sorting.ListSorting,
    session: AsyncSession = Depends(get_db_session),
) -> ListResource[Deposit]:
    deposits, count = await deposit_service.fetch_list(
        session=session,
        user=auth_subject.subject,
        sorting=sorting,
        pagination=pagination,
    )

    return ListResource.from_paginated_results(
        items=[Deposit.model_validate(deposit) for deposit in deposits],
        pagination_params=pagination,
        total_count=count,
    )
