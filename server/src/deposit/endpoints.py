from fastapi import Depends, Query
from ton_core import Address, to_amount

from src.auth.dependencies import AuthorizeWebUser
from src.config import settings
from src.deposit import auth, sorting
from src.deposit.schemas import (
    Deposit,
    DepositOptions,
    DepositTonMemoResponse,
    DepositTonRequestMessage,
    DepositUsdtMemoResponse,
    DepositUsdtRequestMessage,
)
from src.deposit.service import USDT_DEPOSIT_TON_AMOUNT
from src.deposit.service import deposit as deposit_service
from src.kit.pagination import ListResource, PaginationParamsQuery
from src.openapi import APITag, error_responses
from src.postgres import AsyncSession, get_db_session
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
    summary="Deposit request ton",
    description="Request a new ton deposit, it is credited to the balance as USDT",
    responses=error_responses(400),
)
async def request_ton_deposit(
    auth_subject: auth.DepositRequest,
    amount: float = Query(..., description="Amount in TON"),
    session: AsyncSession = Depends(get_db_session),
) -> DepositTonRequestMessage:
    return await deposit_service.create_ton(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/ton/memo",
    summary="Deposit request ton via memo",
    responses=error_responses(400),
    description=(
        "Request a new ton deposit, "
        "but with memo (plain text) instead of base64 payload"
    ),
)
async def request_ton_deposit_via_memo(
    auth_subject: auth.DepositRequest,
    amount: float = Query(..., description="Amount in TON"),
    session: AsyncSession = Depends(get_db_session),
) -> DepositTonMemoResponse:
    return await deposit_service.create_ton_memo(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/usdt",
    responses=error_responses(400),
    description=(
        "Request a new USDT deposit. "
        "Send the returned jetton transfer to your own USDT jetton wallet"
    ),
)
async def request_usdt_deposit(
    auth_subject: auth.DepositRequest,
    amount: float = Query(..., description="Amount in USDT"),
    session: AsyncSession = Depends(get_db_session),
) -> DepositUsdtRequestMessage:
    return await deposit_service.create_usdt(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.post(
    "/usdt/memo",
    responses=error_responses(400),
    description="Request a new USDT deposit, with memo (plain text) to transfer with",
)
async def request_usdt_deposit_via_memo(
    auth_subject: auth.DepositRequest,
    amount: float = Query(..., description="Amount in USDT"),
    session: AsyncSession = Depends(get_db_session),
) -> DepositUsdtMemoResponse:
    return await deposit_service.create_usdt_memo(
        session=session, user=auth_subject.subject, amount=amount
    )


@router.get("/", summary="Deposits list", description="List deposits")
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
