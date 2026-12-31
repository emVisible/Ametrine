"""A2A 公开 Agent Card 的 Ed25519 签名与公钥发布。

签名私钥由应用 ``secret_key`` 经固定域分离派生（不落库、不打印）；
轮换 ``secret_key`` 会改变 ``kid`` 并使旧签名失效。公钥以 JWK (OKP/Ed25519) 公开。
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from src.config import secret_key as app_secret_key

SIGNING_DOMAIN = b"ametrine-a2a-card-signing-v1:"
SIGNATURE_ALGORITHM = "Ed25519"
CANONICALIZATION = "json-sorted-keys-utf8"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _private_key() -> Ed25519PrivateKey:
    seed = hashlib.sha256(
        SIGNING_DOMAIN + str(app_secret_key).encode("utf-8")
    ).digest()
    return Ed25519PrivateKey.from_private_bytes(seed)


def _public_bytes() -> bytes:
    return _private_key().public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def key_id() -> str:
    return "a2a-" + hashlib.sha256(_public_bytes()).hexdigest()[:12]


def public_jwk() -> dict[str, str]:
    return {
        "kty": "OKP",
        "crv": "Ed25519",
        "kid": key_id(),
        "use": "sig",
        "alg": "EdDSA",
        "x": _b64url(_public_bytes()),
    }


def canonical_card_bytes(body: dict[str, Any]) -> bytes:
    return json.dumps(
        body, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _base_card(body: dict[str, Any]) -> dict[str, Any]:
    """签名的卡体：排除两种签名容器，避免签名覆盖自身。"""
    return {
        key: value
        for key, value in body.items()
        if key not in ("signature", "signatures")
    }


def _protected_header_b64() -> str:
    header = {"alg": "EdDSA", "kid": key_id(), "typ": "JOSE"}
    raw = json.dumps(
        header, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return _b64url(raw)


def sign_agent_card(body: dict[str, Any]) -> dict[str, Any]:
    """同时输出 Ametrine 旧式 Ed25519 签名与 A2A v1.0 兼容 JWS `signatures`。

    - 旧式 `signature`: 对去掉 signature/signatures 的卡体做排序键 JSON 签名；
    - A2A v1.0 `signatures`: Flattened JWS，EdDSA 保护头 {alg,kid,typ}，
      payload 为去掉 `signatures` 后的卡体（含旧式 signature）经 JCS 兼容规范化 +
      base64url；签名输入 = protected "." payload。
    """
    base = _base_card(body)
    legacy = _private_key().sign(canonical_card_bytes(base))
    with_legacy = {
        **base,
        "signature": {
            "algorithm": SIGNATURE_ALGORITHM,
            "canonicalization": CANONICALIZATION,
            "kid": key_id(),
            "value": _b64url(legacy),
        },
    }
    protected = _protected_header_b64()
    payload_b64 = _b64url(canonical_card_bytes(with_legacy))
    jws_signature = _private_key().sign(f"{protected}.{payload_b64}".encode("ascii"))
    return {
        **with_legacy,
        "signatures": [
            {
                "protected": protected,
                "signature": _b64url(jws_signature),
            }
        ],
    }


def verify_agent_card(card: dict[str, Any]) -> bool:
    """离线校验旧式卡签名（测试/客户端参考实现）；不依赖私钥。"""
    signature = card.get("signature")
    if not isinstance(signature, dict):
        return False
    if (
        signature.get("algorithm") != SIGNATURE_ALGORITHM
        or signature.get("canonicalization") != CANONICALIZATION
        or signature.get("kid") != key_id()
    ):
        return False
    body = _base_card(card)
    try:
        Ed25519PublicKey.from_public_bytes(_public_bytes()).verify(
            _b64url_decode(str(signature.get("value") or "")),
            canonical_card_bytes(body),
        )
    except (InvalidSignature, ValueError):
        return False
    return True


def verify_jws_signatures(card: dict[str, Any]) -> bool:
    """离线校验 A2A v1.0 JWS `signatures`（任一合法即通过）；不依赖私钥。"""
    signatures = card.get("signatures")
    if not isinstance(signatures, list) or not signatures:
        return False
    payload = {key: value for key, value in card.items() if key != "signatures"}
    payload_b64 = _b64url(canonical_card_bytes(payload))
    public_key = Ed25519PublicKey.from_public_bytes(_public_bytes())
    for entry in signatures:
        if not isinstance(entry, dict):
            continue
        protected = str(entry.get("protected") or "")
        encoded_sig = str(entry.get("signature") or "")
        if not protected or not encoded_sig:
            continue
        try:
            header = json.loads(_b64url_decode(protected).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if (
            not isinstance(header, dict)
            or header.get("alg") != "EdDSA"
            or header.get("kid") != key_id()
            or header.get("typ") != "JOSE"
        ):
            continue
        signing_input = f"{protected}.{payload_b64}".encode("ascii")
        try:
            public_key.verify(_b64url_decode(encoded_sig), signing_input)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False
