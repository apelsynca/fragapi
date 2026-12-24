from ton_core import Address, TextCommentBody, begin_cell

from src.kit.jetton import JETTON_TRANSFER_NOTIFICATION_OP


def get_jetton_notify_raw_body(amount: int, comment: str, *, in_ref: bool) -> str:
    comment_cell = TextCommentBody(comment).serialize()
    builder = (
        begin_cell()
        .store_uint(JETTON_TRANSFER_NOTIFICATION_OP, 32)
        .store_uint(0, 64)
        .store_coins(amount)
        .store_address(Address("UQDljKm7IVGJ8BhR50rnCEJ9nu7QPyJkX_MzF9u1PKSn2U9f"))
    )
    if in_ref:
        builder.store_bit(1).store_ref(comment_cell)
    else:
        builder.store_bit(0).store_slice(comment_cell.begin_parse())
    return builder.end_cell().to_boc().hex()
