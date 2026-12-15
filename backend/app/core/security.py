import base64
from collections import deque
from collections.abc import Callable
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import threading
import time
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_PBKDF2_ITERATIONS = 260_000
_PLACEHOLDER_JWT_SECRETS = {"", "changeme", "change_me_to_a_long_random_jwt_secret"}
_EPHEMERAL_DEV_SECRET = secrets.token_urlsafe(32)

# 云厂商元数据固定主机名与 IP（AWS / GCP / Azure / 阿里云 ECS 100.100.100.200）
_CLOUD_METADATA_HOSTS = {
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
}
_CLOUD_METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}


class AuthError(ValueError):
    """JWT 签发或校验失败。"""


class SSRFBlockedError(ValueError):
    """出站 URL 触发 SSRF 安全策略拦截。"""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def resolve_jwt_secret(configured_secret: str, auth_enabled: bool) -> str:
    """获取 JWT 签名密钥：开启全站鉴权时强制要求在 .env 配置非占位密钥。"""
    cleaned = (configured_secret or "").strip()
    if cleaned.lower() not in _PLACEHOLDER_JWT_SECRETS:
        return cleaned
    if auth_enabled:
        raise AuthError(
            "JWT_SECRET_KEY 未配置或仍为占位符，开启 AUTH_ENABLED=true 时必须在 .env 设置高强度随机密钥。"
        )
    return _EPHEMERAL_DEV_SECRET


def hash_password(password: str) -> str:
    """使用 PBKDF2-HMAC-SHA256 与随机盐哈希密码（纯标准库，跨 Python 版本零兼容风险）。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        _PBKDF2_ITERATIONS,
    )
    return (
        f"pbkdf2_sha256${_PBKDF2_ITERATIONS}$"
        f"{_b64url_encode(salt)}${_b64url_encode(digest)}"
    )


def verify_password(password: str, stored_hash: str) -> bool:
    """常量时间比对密码哈希，防止时序攻击。"""
    try:
        scheme, iter_str, salt_b64, digest_b64 = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = _b64url_decode(salt_b64)
        expected = _b64url_decode(digest_b64)
    except Exception:
        return False

    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return secrets.compare_digest(actual, expected)


def create_access_token(
    claims: dict[str, Any],
    secret: str,
    expire_minutes: int = 720,
) -> str:
    """签发标准 HS256 JWT。"""
    if not secret:
        raise AuthError("JWT secret cannot be empty")

    now = int(time.time())
    payload = dict(claims)
    payload["iat"] = now
    payload["exp"] = now + max(1, expire_minutes) * 60

    header_b64 = _b64url_encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
    )
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(signature)}"


def decode_access_token(token: str, secret: str) -> dict[str, Any]:
    """校验 HS256 签名与过期时间，返回 JWT payload。"""
    if not token or not secret:
        raise AuthError("Missing token or secret")

    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("Malformed JWT token")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        if header.get("alg") != "HS256":
            raise AuthError("Unsupported JWT algorithm")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not secrets.compare_digest(actual_sig, expected_sig):
            raise AuthError("Invalid JWT signature")
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except AuthError:
        raise
    except Exception as exc:
        raise AuthError(f"Failed to decode JWT: {exc}") from exc

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or time.time() >= exp:
        raise AuthError("JWT token expired")
    return payload


def _default_dns_resolver(hostname: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(hostname, None)
    except OSError:
        return []
    return list({info[4][0] for info in infos if info[4]})


def _parse_allowed_hosts(raw: str | set[str] | None) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, set):
        return {h.strip().lower() for h in raw if h.strip()}
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def validate_outbound_url(
    url: str,
    *,
    block_cloud_metadata: bool = True,
    block_private_ips: bool = False,
    allowed_hosts: str | set[str] | None = None,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """出站 URL SSRF 安全校验：拦截非 HTTP 协议、云元数据地址与受限内网段。"""
    cleaned = (url or "").strip()
    if not cleaned:
        raise SSRFBlockedError("Outbound URL cannot be empty")
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise SSRFBlockedError("Outbound URL contains illegal control characters")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFBlockedError(f"Blocked URL scheme '{scheme}': only http/https are allowed")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SSRFBlockedError("Outbound URL missing hostname")

    allow_set = _parse_allowed_hosts(allowed_hosts)
    if block_cloud_metadata and hostname in _CLOUD_METADATA_HOSTS:
        raise SSRFBlockedError(f"Blocked cloud metadata host: {hostname}")

    # 解析目标 IP（支持直接 IP 字面量或 DNS 解析结果）
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        ips.append(ipaddress.ip_address(hostname))
    except ValueError:
        resolver = dns_resolver or _default_dns_resolver
        for raw_ip in resolver(hostname):
            try:
                ips.append(ipaddress.ip_address(raw_ip))
            except ValueError:
                continue

    for ip in ips:
        if block_cloud_metadata:
            if ip in _CLOUD_METADATA_IPS or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                raise SSRFBlockedError(f"Blocked unsafe metadata/link-local target IP: {ip}")

        if block_private_ips and hostname not in allow_set and str(ip) not in allow_set:
            if ip.is_private or ip.is_loopback or ip.is_reserved:
                raise SSRFBlockedError(
                    f"Blocked private/loopback target '{hostname}' ({ip}) under SSRF_BLOCK_PRIVATE_IPS policy"
                )

    return cleaned


class SlidingWindowRateLimiter:
    """线程安全的轻量内存滑动窗口限流器（零 Redis 依赖，适配 2核2G 云主机）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_and_record(
        self,
        key: str,
        limit: int,
        window_seconds: float = 60.0,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """校验是否超限并记录本次请求；返回 (是否放行, 剩余需等待秒数)。"""
        if limit <= 0:
            return True, 0

        ts = time.monotonic() if now is None else now
        cutoff = ts - window_seconds

        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq

            while dq and dq[0] <= cutoff:
                dq.popleft()

            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (ts - dq[0])) + 1)
                return False, retry_after

            dq.append(ts)
            return True, 0

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


ai_rate_limiter = SlidingWindowRateLimiter()
