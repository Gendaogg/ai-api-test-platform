from app.engine.context import RuntimeContext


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