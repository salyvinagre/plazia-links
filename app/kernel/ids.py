"""Links owns public UUIDv7s and the immutable keys in private mutation receipts."""

from typing import ClassVar, Self
from uuid import UUID

from shared_kernel import CanonicalId


class _ReceiptId(CanonicalId):
    _kind: ClassVar[str]

    @property
    def v1_key(self) -> str:
        return f"{self._kind}_{self.uuid.hex}"

    @classmethod
    def from_v1_key(cls, key: str) -> Self:
        value = cls(uuid=UUID(key[4:]))
        if value.v1_key != key:
            raise ValueError("Invalid Links receipt key")
        return value


class LinkId(_ReceiptId):
    _kind = "lnk"


class PoolId(_ReceiptId):
    _kind = "lpl"


class PixelId(_ReceiptId):
    _kind = "lpx"


def receipt_text(value: object) -> str:
    return value.v1_key if isinstance(value, _ReceiptId) else str(value)
