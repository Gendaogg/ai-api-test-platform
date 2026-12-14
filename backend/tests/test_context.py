import base64
import hashlib
import hmac
import re

from app.engine.context import RuntimeContext, VAR_PATTERN
from app.engine.functions import list_builtin_functions


def test_render_embedded_string() -> None:
    """普通嵌入替换、带空格占位符、多变量同时替换。"""
    ctx = RuntimeContext({"token": "abc123", "uid": 1001, "oid": 99})
    assert ctx.render("Bearer {{token}}") == "Bearer abc123"
    assert ctx.render("/users/{{ uid }}/orders/{{oid}}") == "/users/1001/orders/99"


def test_runtime_vars_override_env_vars() -> None:
    """优先级：runtime_vars 覆盖同名 env_vars。"""
    ctx = RuntimeContext({"token": "old_token", "host": "dev.local"})
    ctx.set("token", "new_token")

    assert ctx.render("Bearer {{token}}") == "Bearer new_token"
    assert ctx.render("{{host}}") == "dev.local"


def test_render_preserve_types() -> None:
    """纯占位符必须保留原始数据类型，不能全变成字符串。"""
    ctx = RuntimeContext(
        {
            "uid": 1001,
            "is_vip": True,
            "price": 19.9,
            "empty": None,
            "ids": [1, 2, 3],
            "meta": {"role": "admin"},
        }
    )

    uid = ctx.render("{{uid}}")
    assert uid == 1001 and type(uid) is int

    is_vip = ctx.render("{{ is_vip }}")
    assert is_vip is True

    assert ctx.render("{{price}}") == 19.9
    assert ctx.render("{{empty}}") is None
    assert ctx.render("{{ids}}") == [1, 2, 3]
    assert ctx.render("{{meta}}") == {"role": "admin"}


def test_render_nested_dict_and_list() -> None:
    """多层嵌套 dict/list 递归渲染，且不能修改原始模板。"""
    ctx = RuntimeContext({"token": "xyz", "uid": 42, "tag": "smoke"})
    template = {
        "headers": {"Authorization": "Bearer {{token}}"},
        "body": {
            "user_id": "{{uid}}",
            "items": [{"name": "item-{{tag}}"}, "{{uid}}", 999],
        },
    }

    result = ctx.render(template)

    assert result == {
        "headers": {"Authorization": "Bearer xyz"},
        "body": {
            "user_id": 42,
            "items": [{"name": "item-smoke"}, 42, 999],
        },
    }
    # 确认原模板没被原地改脏
    assert template["body"]["user_id"] == "{{uid}}"


def test_render_missing_variable() -> None:
    """不存在的变量保持原占位符不变。"""
    ctx = RuntimeContext({"name": "alice"})
    assert ctx.render("{{missing}}") == "{{missing}}"
    assert ctx.render("hello {{name}}, code={{unknown}}") == "hello alice, code={{unknown}}"


def test_update_and_falsy_values() -> None:
    """值为 0 / False / '' / None 时依然算“存在”，且 runtime 能覆盖 env。"""
    ctx = RuntimeContext({"flag": True, "count": 10, "note": "hi"})
    ctx.update({"flag": False, "count": 0, "note": "", "opt": None})

    assert ctx.render("{{flag}}") is False
    count = ctx.render("{{count}}")
    assert count == 0 and type(count) is int
    assert ctx.render("{{note}}") == ""
    assert ctx.render("{{opt}}") is None
    assert ctx.render("count={{count}}") == "count=0"


def test_render_non_string_passthrough() -> None:
    """非字符串/字典/列表的基础类型，原样返回。"""
    ctx = RuntimeContext()
    assert ctx.render(123) == 123
    assert ctx.render(None) is None
    assert ctx.render(True) is True


def test_builtin_numeric_functions_preserve_int_type() -> None:
    """纯动态函数占位符返回数值时保留 int 类型（而非字符串）。"""
    ctx = RuntimeContext()

    ts = ctx.render("{{$timestamp}}")
    ts_ms = ctx.render("{{ $timestamp_ms }}")
    num = ctx.render("{{$random_int(10, 20)}}")

    assert type(ts) is int and ts > 1_700_000_000
    assert type(ts_ms) is int and ts_ms >= ts * 1000
    assert type(num) is int and 10 <= num <= 20


def test_builtin_unique_generators_and_embedded_rendering() -> None:
    """覆盖 uuid / random_str / random_email / random_phone / now 及混合嵌入替换。"""
    ctx = RuntimeContext({"env": "staging"})

    uid1 = ctx.render("{{$uuid}}")
    uid2 = ctx.render("{{$uuid}}")
    assert uid1 != uid2
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", uid1)

    short = ctx.render("{{$uuid_short(6)}}")
    assert len(short) == 6 and re.fullmatch(r"[0-9a-f]{6}", short)

    rand_str = ctx.render("{{$random_str(12)}}")
    assert len(rand_str) == 12 and rand_str.isalnum()

    email1 = ctx.render("{{$random_email}}")
    email2 = ctx.render("{{$random_email(acme.test)}}")
    assert email1 != email2
    assert email1.endswith("@example.com")
    assert email2.endswith("@acme.test")

    phone = ctx.render("{{$random_phone}}")
    assert len(phone) == 11 and phone.startswith("138") and phone.isdigit()

    date_str = ctx.render("{{$now(%Y-%m-%d)}}")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str)

    embedded = ctx.render("user-{{env}}-{{$uuid_short(8)}}")
    assert re.fullmatch(r"user-staging-[0-9a-f]{8}", embedded)


def test_builtin_hash_and_signature_with_context_vars_and_quoted_literals() -> None:
    """函数参数支持直接引用上下文变量、带引号字面量（含逗号）及 runtime 优先级。"""
    ctx = RuntimeContext({"password": "env_secret", "api_secret": "k_sign", "payload": "order=1"})
    ctx.set("password", "runtime_secret")

    # 未加引号的参数名命中上下文时，使用 runtime_vars > env_vars 的值
    assert ctx.render("{{$md5(password)}}") == hashlib.md5(b"runtime_secret").hexdigest()
    assert ctx.render("{{$sha256(payload)}}") == hashlib.sha256(b"order=1").hexdigest()

    # 加引号时强制按字面量处理，即使与上下文变量重名也不替换
    assert ctx.render("{{$md5('password')}}") == hashlib.md5(b"password").hexdigest()

    # 带引号且包含逗号和空格的参数不会切分错乱
    assert ctx.render("Basic {{$base64('admin,test:123')}}") == (
        "Basic " + base64.b64encode(b"admin,test:123").decode("ascii")
    )

    # 双参数 HMAC-SHA256 签名
    expected_sig = hmac.new(b"k_sign", b"order=1", hashlib.sha256).hexdigest()
    assert ctx.render("{{$hmac_sha256(api_secret, payload)}}") == expected_sig


def test_builtin_function_invalid_or_unknown_preserves_placeholder() -> None:
    """未知函数、非法参数、越界长度、未闭合引号与 bool 冒充 int 均安全降级保留原样。"""
    ctx = RuntimeContext({"flag": True})

    # 未知函数与越界/非法参数不抛异常，原样保留
    assert ctx.render("{{$not_exist}}") == "{{$not_exist}}"
    assert ctx.render("{{$random_int(100, 10)}}") == "{{$random_int(100, 10)}}"
    assert ctx.render("{{$random_str(9999)}}") == "{{$random_str(9999)}}"
    assert ctx.render('{{$md5("unclosed)}}') == '{{$md5("unclosed)}}'
    assert ctx.render("{{$random_str(flag)}}") == "{{$random_str(flag)}}"
    assert ctx.render("prefix-{{$unknown(1)}}-suffix") == "prefix-{{$unknown(1)}}-suffix"

    # 确保 VAR_PATTERN 仍仅匹配普通变量，不误扫 $ 动态函数（保护路径参数提取）
    assert VAR_PATTERN.findall("/orgs/{{oid}}/items/{{$uuid_short}}") == ["oid"]
    assert "random_email" in list_builtin_functions()