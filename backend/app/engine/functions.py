import base64
from collections.abc import Callable
from datetime import datetime
import hashlib
import hmac
import logging
import random
import re
import secrets
import string
import time
from typing import Any
import uuid

logger = logging.getLogger(__name__)

# 匹配 $func 或 $func(arg1, arg2)
FUNC_EXPR_PATTERN = re.compile(r"^\$([a-zA-Z0-9_]+)(?:\((.*)\))?$", flags=re.DOTALL)
IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z0-9_]+$")

ALPHANUM_CHARS = string.ascii_lowercase + string.digits
MAX_RANDOM_STR_LEN = 256
MAX_UUID_SHORT_LEN = 32


def _to_str(value: Any) -> str:
    return "" if value is None else str(value)


def _parse_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"Argument '{name}' must be an integer, got bool")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        return int(value.strip())
    raise ValueError(f"Argument '{name}' must be an integer, got {value!r}")


def _split_raw_args(raw_args: str) -> list[tuple[str, bool]]:
    """引号感知的参数切分器（严禁使用 eval），返回 [(参数文本, 是否带引号), ...]。"""
    if not raw_args or not raw_args.strip():
        return []

    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote_char: str | None = None
    escaped = False
    has_quotes = False

    def _flush() -> None:
        nonlocal has_quotes
        text = "".join(buf)
        if not has_quotes:
            text = text.strip()
            if text == "":
                raise ValueError("Empty argument in function call")
        tokens.append((text, has_quotes))
        buf.clear()
        has_quotes = False

    i = 0
    length = len(raw_args)
    while i < length:
        ch = raw_args[i]

        if quote_char is not None:
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote_char:
                quote_char = None
                # 闭合引号后只允许紧跟空白或逗号
                j = i + 1
                while j < length and raw_args[j].isspace():
                    j += 1
                if j < length and raw_args[j] != ",":
                    raise ValueError(f"Unexpected characters after closing quote: {raw_args[j:]!r}")
                i = j - 1
            else:
                buf.append(ch)
        else:
            if ch in ("'", '"'):
                if "".join(buf).strip():
                    raise ValueError("Unexpected quote inside unquoted argument")
                buf.clear()
                quote_char = ch
                has_quotes = True
            elif ch == ",":
                _flush()
            else:
                buf.append(ch)
        i += 1

    if quote_char is not None:
        raise ValueError("Unclosed quote in function arguments")

    _flush()
    return tokens


def _resolve_arguments(
    raw_args: str | None,
    resolver: Callable[[str], tuple[bool, Any]] | None = None,
) -> list[Any]:
    """解析参数列表：带引号一律视为字面量，未带引号且命中上下文变量名时优先取变量值。"""
    if not raw_args or not raw_args.strip():
        return []

    parsed: list[Any] = []
    for text, is_quoted in _split_raw_args(raw_args):
        if is_quoted:
            parsed.append(text)
            continue

        if resolver is not None and IDENTIFIER_PATTERN.fullmatch(text):
            found, value = resolver(text)
            if found:
                parsed.append(value)
                continue

        parsed.append(text)
    return parsed


# ---------- 内置动态函数白名单实现（纯 Python 标准库） ----------


def _fn_timestamp() -> int:
    """当前 Unix 秒级时间戳（返回 int）。"""
    return int(time.time())


def _fn_timestamp_ms() -> int:
    """当前 Unix 毫秒级时间戳（返回 int）。"""
    return int(time.time() * 1000)


def _fn_uuid() -> str:
    """标准 UUID v4 字符串。"""
    return str(uuid.uuid4())


def _fn_uuid_short(length: Any = 12) -> str:
    """短十六进制唯一串，默认 12 位（1~32）。"""
    size = _parse_int(length, "length")
    if size < 1 or size > MAX_UUID_SHORT_LEN:
        raise ValueError(f"uuid_short length must be between 1 and {MAX_UUID_SHORT_LEN}")
    return uuid.uuid4().hex[:size]


def _fn_random_int(min_val: Any = 1, max_val: Any = 999999) -> int:
    """闭区间 [min_val, max_val] 随机整数（返回 int）。"""
    low = _parse_int(min_val, "min_val")
    high = _parse_int(max_val, "max_val")
    if low > high:
        raise ValueError(f"random_int min ({low}) cannot exceed max ({high})")
    return random.randint(low, high)


def _fn_random_str(length: Any = 8) -> str:
    """随机小写字母与数字组合字符串，默认 8 位（1~256）。"""
    size = _parse_int(length, "length")
    if size < 1 or size > MAX_RANDOM_STR_LEN:
        raise ValueError(f"random_str length must be between 1 and {MAX_RANDOM_STR_LEN}")
    return "".join(secrets.choice(ALPHANUM_CHARS) for _ in range(size))


def _fn_random_email(domain: Any = "example.com") -> str:
    """随机唯一测试邮箱，避免重复注册/创建时撞 409 冲突。"""
    dom = _to_str(domain).strip()
    if not dom or " " in dom or "@" in dom:
        raise ValueError(f"Invalid email domain: {domain!r}")
    return f"autotest_{uuid.uuid4().hex[:8]}@{dom}"


def _fn_random_phone() -> str:
    """随机 11 位测试手机号（138 号段）。"""
    return f"138{secrets.randbelow(10**8):08d}"


def _fn_now(fmt: Any = "%Y-%m-%dT%H:%M:%S") -> str:
    """当前时间按指定格式输出，默认 ISO-8601。"""
    fmt_str = _to_str(fmt)
    if not fmt_str:
        raise ValueError("now format string cannot be empty")
    return datetime.now().strftime(fmt_str)


def _fn_md5(text: Any) -> str:
    """计算文本的小写 MD5 哈希值。"""
    return hashlib.md5(_to_str(text).encode("utf-8")).hexdigest()


def _fn_sha256(text: Any) -> str:
    """计算文本的小写 SHA-256 哈希值。"""
    return hashlib.sha256(_to_str(text).encode("utf-8")).hexdigest()


def _fn_base64(text: Any) -> str:
    """将文本按 UTF-8 编码为 Base64 字符串。"""
    return base64.b64encode(_to_str(text).encode("utf-8")).decode("ascii")


def _fn_hmac_sha256(secret: Any, message: Any) -> str:
    """计算 HMAC-SHA256 小写十六进制签名（常用于开放 API 签名鉴权）。"""
    return hmac.new(
        _to_str(secret).encode("utf-8"),
        _to_str(message).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


BUILTIN_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "timestamp": _fn_timestamp,
    "timestamp_ms": _fn_timestamp_ms,
    "uuid": _fn_uuid,
    "uuid_short": _fn_uuid_short,
    "random_int": _fn_random_int,
    "random_str": _fn_random_str,
    "random_email": _fn_random_email,
    "random_phone": _fn_random_phone,
    "now": _fn_now,
    "md5": _fn_md5,
    "sha256": _fn_sha256,
    "base64": _fn_base64,
    "hmac_sha256": _fn_hmac_sha256,
}


def list_builtin_functions() -> list[str]:
    """返回所有受支持的内置动态函数名（按字母序）。"""
    return sorted(BUILTIN_FUNCTIONS.keys())


def evaluate_builtin_function(
    expression: str,
    resolver: Callable[[str], tuple[bool, Any]] | None = None,
) -> tuple[bool, Any]:
    """执行 $func 或 $func(args...) 表达式，返回 (ok, value)。

    未知函数或参数非法时仅记录 warning 并返回 (False, None)，由上层原样保留占位符。
    """
    match = FUNC_EXPR_PATTERN.fullmatch(expression.strip())
    if not match:
        return False, None

    func_name = match.group(1)
    raw_args = match.group(2)

    func = BUILTIN_FUNCTIONS.get(func_name)
    if func is None:
        logger.warning("Unknown builtin function '$%s' in expression '%s'", func_name, expression)
        return False, None

    try:
        args = _resolve_arguments(raw_args, resolver=resolver)
        return True, func(*args)
    except (TypeError, ValueError) as exc:
        logger.warning("Failed to evaluate builtin function '%s': %s", expression, exc)
        return False, None
