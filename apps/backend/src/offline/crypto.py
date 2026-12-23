"""离线/备份加密原语：租户根密钥信封加密 + 空间子密钥派生 + AES-256-GCM 备份。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.config import secret_key

TENANT_KEY_BYTES = 32
NONCE_BYTES = 12
BACKUP_KIND = "ametrine_offline_backup"
BACKUP_VERSION = 1


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str) -> bytes:
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("密文不是合法 base64") from exc


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _kek() -> bytes:
    """服务主密钥 → 租户密钥包装 KEK；与 JWT 用途通过 info 隔离。"""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"ametrine:tenant-key-kek:v1",
        info=b"wrap-tenant-root-key",
    ).derive(secret_key.encode("utf-8"))


def _tenant_key_aad(tenant_id: int, version: int) -> bytes:
    return f"ametrine:tenant-key:{int(tenant_id)}:v{int(version)}".encode("utf-8")


def generate_tenant_key() -> bytes:
    return os.urandom(TENANT_KEY_BYTES)


def wrap_tenant_key(tenant_id: int, version: int, raw_key: bytes) -> str:
    if len(raw_key) != TENANT_KEY_BYTES:
        raise ValueError("租户根密钥长度必须为 32 字节")
    nonce = os.urandom(NONCE_BYTES)
    ciphertext = AESGCM(_kek()).encrypt(
        nonce, raw_key, _tenant_key_aad(tenant_id, version)
    )
    return b64e(nonce + ciphertext)


def unwrap_tenant_key(tenant_id: int, version: int, wrapped: str) -> bytes:
    blob = b64d(wrapped)
    if len(blob) <= NONCE_BYTES:
        raise ValueError("租户根密钥密文不完整")
    nonce, ciphertext = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
    try:
        return AESGCM(_kek()).decrypt(
            nonce, ciphertext, _tenant_key_aad(tenant_id, version)
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError("租户根密钥无法解开（主密钥变更或密文损坏）") from exc


def derive_space_key(
    tenant_key: bytes, tenant_id: int, version: int, space: str
) -> bytes:
    """租户根密钥 → 空间子密钥（HKDF-SHA256）；不落库、按需派生。"""
    label = (space or "").strip()
    if not label or len(label) > 64:
        raise ValueError("空间名不合法")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=f"ametrine:tenant:{int(tenant_id)}:v{int(version)}".encode("utf-8"),
        info=f"space:{label}".encode("utf-8"),
    ).derive(tenant_key)


def encrypt_backup_payload(
    tenant_key: bytes,
    *,
    tenant_id: int,
    version: int,
    space: str,
    payload: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    key = derive_space_key(tenant_key, tenant_id, version, space)
    nonce = os.urandom(NONCE_BYTES)
    plaintext = canonical_json(payload)
    header = {
        "v": BACKUP_VERSION,
        "kind": BACKUP_KIND,
        "tenant_id": int(tenant_id),
        "space": space,
        "key_version": int(version),
        "cipher": "AES-256-GCM",
    }
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, canonical_json(header))
    return {
        **header,
        "created_at": created_at,
        "nonce": b64e(nonce),
        "ciphertext": b64e(ciphertext),
        "ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
        "bytes": len(ciphertext),
    }


def decrypt_backup_payload(
    tenant_key: bytes, envelope: dict[str, Any]
) -> dict[str, Any]:
    if envelope.get("kind") != BACKUP_KIND:
        raise ValueError("不是 Ametrine 加密离线备份")
    if envelope.get("v") != BACKUP_VERSION:
        raise ValueError("备份版本不受支持")
    if envelope.get("cipher") != "AES-256-GCM":
        raise ValueError("备份加密算法不受支持")
    tenant_id = int(envelope["tenant_id"])
    version = int(envelope["key_version"])
    space = str(envelope.get("space") or "personal")
    header = {
        "v": BACKUP_VERSION,
        "kind": BACKUP_KIND,
        "tenant_id": tenant_id,
        "space": space,
        "key_version": version,
        "cipher": "AES-256-GCM",
    }
    key = derive_space_key(tenant_key, tenant_id, version, space)
    ciphertext = b64d(str(envelope.get("ciphertext") or ""))
    expected_sha = str(envelope.get("ciphertext_sha256") or "")
    if expected_sha and hashlib.sha256(ciphertext).hexdigest() != expected_sha:
        raise ValueError("备份密文校验和不一致")
    nonce = b64d(str(envelope.get("nonce") or ""))
    if len(nonce) != NONCE_BYTES:
        raise ValueError("备份 nonce 不合法")
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, canonical_json(header))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("备份无法解密（密钥版本不匹配或密文损坏）") from exc
    payload = json.loads(plaintext.decode("utf-8"))
    if int(payload.get("tenant_id") or 0) != tenant_id:
        raise ValueError("备份载荷租户与头部不一致")
    if str(payload.get("space") or "") != space:
        raise ValueError("备份载荷空间与头部不一致")
    if int(payload.get("key_version") or 0) != version:
        raise ValueError("备份载荷密钥版本与头部不一致")
    return payload
