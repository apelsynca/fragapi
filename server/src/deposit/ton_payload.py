import base64
import re
from typing import Self

from pytonapi.rest.models import Transaction as TonAPITransaction
from ton_core import Cell, begin_cell


class TonDepositPayload:
    COMMENT_TEMPLATE = "FragAPI top-up\n\nRef#{}"
    COMMENT_PATTERN = r"[\w\-\ ]+\n\nRef#(.+)"

    def __init__(self, ref_hash: str) -> None:
        self.ref_hash = ref_hash

    def get_cell(self) -> Cell:
        return (
            begin_cell()
            .store_uint(0, 32)
            .store_snake_string(self.COMMENT_TEMPLATE.format(self.ref_hash))
            .end_cell()
        )

    def get_base64(self) -> str:
        payload_boc = self.get_cell().to_boc()
        return base64.b64encode(payload_boc).decode("utf-8")

    def get_memo(self) -> str:
        """Get memo (comment) for payload"""
        return self.COMMENT_TEMPLATE.format(self.ref_hash)

    @classmethod
    def from_tonapi_transaction(cls, tonapi_transaction: TonAPITransaction) -> Self:
        if tonapi_transaction.in_msg is None:
            raise ValueError("no in_msg provided")

        if (
            tonapi_transaction.in_msg.decoded_body is None
            or tonapi_transaction.in_msg.decoded_op_name != "text_comment"
        ):
            raise ValueError("op name is not text_comment")

        text = tonapi_transaction.in_msg.decoded_body.get("text", None)
        return cls.from_comment(text)

    @classmethod
    def from_comment(cls, text: str | None) -> Self:
        if not isinstance(text, str) or not text:  # string + non-empty
            raise ValueError("no comment text")

        match = re.match(pattern=cls.COMMENT_PATTERN, string=text)
        if match is None:
            raise ValueError("wrong comment text")

        return cls(ref_hash=match.group(1))
