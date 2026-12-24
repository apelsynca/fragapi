from ton_core import Cell, Transaction, normalize_hash

from src.config import settings
from src.wallet.ton import NETWORK, create_toncenter


async def find_wallet_transaction(expected_hash: str, since: float) -> str | None:
    """Resolve a signed external message to its wallet transaction, never resend."""
    # Lookup tasks must not close the worker's shared sending HTTP client.
    toncenter_client = create_toncenter(NETWORK)
    async with toncenter_client:
        cursor: tuple[int, str] | None = None
        for _ in range(100):
            bc_trans_result = await toncenter_client.provider.get_transactions(
                address=settings.TON_ADDRESS,
                limit=100,
                lt=cursor[0] if cursor else None,
                from_hash=cursor[1] if cursor else None,
            )
            page = bc_trans_result.result or []
            oldest = None
            for bc_trans in page:
                if bc_trans.data is None:
                    continue
                cell = Cell.one_from_boc(bc_trans.data)
                bc_transaction = Transaction.deserialize(cell_slice=cell.begin_parse())
                if not isinstance(bc_transaction, Transaction):
                    raise TypeError("Expected a deserialized TON transaction")
                oldest = bc_transaction
                if (
                    bc_transaction.in_msg is None
                    or not bc_transaction.in_msg.is_external
                ):
                    continue
                ext_msg_hash = normalize_hash(bc_transaction.in_msg)
                if expected_hash != ext_msg_hash:
                    continue
                return bc_transaction.cell.hash.hex()
            if oldest is None or oldest.now < since or len(page) < 100:
                break
            next_cursor = (oldest.lt, oldest.cell.hash.hex())
            if next_cursor == cursor:
                break
            cursor = next_cursor

    return None
