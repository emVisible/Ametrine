"""远程 Provider 凭据的对称加密（AES-256-GCM）。

为什么单独一个密钥：`.env` 里的 `SECRET_KEY` 是 JWT 签名密钥，轮换它会让所有登录失效；
如果把 provider key 也用它加密，一次 JWT 密钥轮换就把所有已接入的 provider 弄成不可解。
`PROVIDER_KEY_ENCRYPTION_KEY` 是 32 字节 urlsafe-base64，留空 = 远程 provider 禁用，
本地 Xinference 不受影响（这是升级路径的默认态，老部署什么都不用改）。

存法：随机 12 字节 nonce + 密文；AAD = `provider:<id>`，密文挪到别的 provider 行上解不开。
明文只在构造 provider 请求句柄时出现，不进快照、不进日志、不进响应。
"""

from __future__ import annotations

import base64
import os

from src import config

ENV_NAME = "PROVIDER_KEY_ENCRYPTION_KEY"
_NONCE_BYTES = 12
_KEY_BYTES = 32


class CryptoUnavailable(RuntimeError):
    """没配密钥 / 密钥不合法 / 解密失败。远程写入与调用都该关掉，但应用要能起来。"""


def _raw_key() -> bytes | None:
    value = (os.environ.get(ENV_NAME) or "").strip()
    if not value:
        value = str(getattr(config, "provider_key_encryption_key", "") or "").strip()
    if not value:
        return None
    try:
        pad = "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode(value + pad)
    except Exception as exc:  # noqa: BLE001
        raise CryptoUnavailable(
            f"{ENV_NAME} 不是合法的 base64url 字符串"
        ) from exc
    if len(raw) != _KEY_BYTES:
        raise CryptoUnavailable(
            f"{ENV_NAME} 解码后是 {len(raw)} 字节，要求 {_KEY_BYTES} 字节"
        )
    return raw


def available() -> bool:
    try:
        return _raw_key() is not None
    except CryptoUnavailable:
        return False


def generate_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(_KEY_BYTES)).decode().rstrip("=")


def aad_for(provider_id: int) -> bytes:
    return f"provider:{int(provider_id)}".encode()


def hint(plaintext: str) -> str:
    text = (plaintext or "").strip()
    if len(text) <= 4:
        return "…" if text else ""
    return "…" + text[-4:]


def encrypt(plaintext: str, *, aad: bytes) -> tuple[bytes, bytes]:
    key = _raw_key()
    if key is None:
        raise CryptoUnavailable(
            f"未配置 {ENV_NAME}，不能保存远程 Provider 密钥。生成一个："
            'python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'
        )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return ciphertext, nonce


def decrypt(ciphertext: bytes, nonce: bytes, *, aad: bytes) -> str:
    key = _raw_key()
    if key is None:
        raise CryptoUnavailable(f"未配置 {ENV_NAME}，无法解密 Provider 凭据")
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        plain = AESGCM(key).decrypt(nonce, bytes(ciphertext), aad)
    except InvalidTag as exc:
        raise CryptoUnavailable(
            "Provider 凭据解密失败：密钥换了，或密文被改动"
        ) from exc
    return plain.decode("utf-8")
