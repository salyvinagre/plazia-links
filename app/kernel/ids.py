"""Links owns public UUIDv7s and the immutable keys in private mutation receipts."""

from shared_kernel.canonical_ids import V1KeyId


class PoolId(V1KeyId):
    _v1_kind = "lpl"


class PixelId(V1KeyId):
    _v1_kind = "lpx"


def receipt_text(value: object) -> str:
    return value.v1_key if isinstance(value, V1KeyId) else str(value)
