"""跨租户共享密钥包裹：可信本地节点用接收租户根密钥派生 KEK 包裹/解包共享密钥。"""

from __future__ import annotations

import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.offline import crypto
from src.offline.backup import TenantKeyService

NONCE_BYTES = 12


def _wrap_kek(tenant_key: bytes, *, tenant_id: int, contract_id: str, version: int) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=f"ametrine:share:{contract_id}:v{int(version)}".encode("utf-8"),
        info=f"tenant:{int(tenant_id)}".encode("utf-8"),
    ).derive(tenant_key)


def _aad(*, tenant_id: int, contract_id: str, version: int) -> bytes:
    return (
        f"ametrine:share-contract:{contract_id}:v{int(version)}:to:{int(tenant_id)}"
    ).encode("utf-8")


async def wrap_share_key(
    db,
    *,
    tenant_id: int,
    contract_id: str,
    version: int,
    raw_key: bytes,
    created_by: int | None = None,
) -> tuple[str, int]:
    if len(raw_key) != 32:
        raise ValueError("共享空间密钥长度必须为 32 字节")
    keys = TenantKeyService(db)
    row, _created = await keys.ensure_active(int(tenant_id), created_by=created_by)
    tenant_key = await keys.unwrap(row)
    kek = _wrap_kek(
        tenant_key,
        tenant_id=int(tenant_id),
        contract_id=str(contract_id),
        version=int(version),
    )
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(kek).encrypt(
        nonce,
        raw_key,
        _aad(
            tenant_id=int(tenant_id),
            contract_id=str(contract_id),
            version=int(version),
        ),
    )
    return crypto.b64e(nonce + ciphertext), int(row.version)


async def unwrap_share_key(
    db,
    *,
    tenant_id: int,
    contract_id: str,
    version: int,
    wrapped_key: str,
    recipient_key_version: int,
) -> bytes:
    keys = TenantKeyService(db)
    key_row = await keys.key_for_version(int(tenant_id), int(recipient_key_version))
    tenant_key = await keys.unwrap(key_row)
    blob = crypto.b64d(wrapped_key)
    if len(blob) <= NONCE_BYTES:
        raise ValueError("共享密钥包裹不完整")
    nonce, ciphertext = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
    kek = _wrap_kek(
        tenant_key,
        tenant_id=int(tenant_id),
        contract_id=str(contract_id),
        version=int(version),
    )
    try:
        return AESGCM(kek).decrypt(
            nonce,
            ciphertext,
            _aad(
                tenant_id=int(tenant_id),
                contract_id=str(contract_id),
                version=int(version),
            ),
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError("共享密钥无法解包（租户密钥或密文不匹配）") from exc
