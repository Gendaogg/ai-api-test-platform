import re
from typing import Any

from app.engine.functions import evaluate_builtin_function

# 匹配纯变量名 {{变量名}}（保留导出，供路径变量扫描等既有逻辑复用）
VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")

# 匹配渲染占位符：支持普通变量 {{token}} 与内置动态函数 {{$timestamp}} / {{$random_int(1, 100)}}
PLACEHOLDER_PATTERN = re.compile(
    r"\{\{\s*([a-zA-Z0-9_]+|\$[a-zA-Z0-9_]+(?:\([^}]*\))?)\s*\}\}"
)


class RuntimeContext:
    """测试执行时的变量上下文与 {{var}} 递归渲染器。"""

    def __init__(self, env_vars: dict[str, Any] | None = None) -> None:
        # 拷贝一份环境全局变量，避免外部改动原字典影响到这里
        self.env_vars: dict[str, Any] = dict(env_vars) if env_vars else {}
        # 存放上游接口执行后动态提取的变量
        self.runtime_vars: dict[str, Any] = {}

    # ---------- 第 1 块：基础字典读写（1~4 行一个） ----------

    def set(self, name: str, value: Any) -> None:
        """设置单个运行时变量。"""
        self.runtime_vars[name] = value

    def update(self, variables: dict[str, Any]) -> None:
        """批量更新运行时变量（供后续提取器调用）。"""
        self.runtime_vars.update(variables)

    def has(self, name: str) -> bool:
        """判断变量是否存在（用 in 查键名，避免 0/False/None 被误判为不存在）。"""
        return name in self.runtime_vars or name in self.env_vars

    def get(self, name: str, default: Any = None) -> Any:
        """按 runtime_vars > env_vars 优先级取值。"""
        if name in self.runtime_vars:
            return self.runtime_vars[name]
        if name in self.env_vars:
            return self.env_vars[name]
        return default

    # ---------- 第 2 块：递归遍历（剥洋葱） ----------

    def render(self, data: Any) -> Any:
        """递归渲染字符串、字典、列表中的 {{var}} 占位符，不修改原入参。"""
        if isinstance(data, str):
            return self._render_str(data)
        if isinstance(data, dict):
            return {k: self.render(v) for k, v in data.items()}
        if isinstance(data, list):
            return [self.render(item) for item in data]
        return data

    # ---------- 第 3 块：正则替换单个字符串（变量 + 内置动态函数） ----------

    def _lookup_var(self, name: str) -> tuple[bool, Any]:
        if self.has(name):
            return True, self.get(name)
        return False, None

    def _resolve_expression(self, expr: str) -> tuple[bool, Any]:
        """以 $ 开头视为内置动态函数，否则按 runtime_vars > env_vars 查找变量。"""
        if expr.startswith("$"):
            return evaluate_builtin_function(expr, resolver=self._lookup_var)
        return self._lookup_var(expr)

    def _render_str(self, text: str) -> Any:
        """纯占位符保留原类型（如 int/bool），嵌入式占位符转字符串拼接。"""
        # 情况 1：整个字符串就是一个占位符，例如 "{{uid}}" 或 "{{$timestamp}}"
        full_match = PLACEHOLDER_PATTERN.fullmatch(text)
        if full_match:
            found, value = self._resolve_expression(full_match.group(1))
            if found:
                return value
            return text

        # 情况 2：占位符嵌在字符串里面，例如 "Bearer {{token}}" 或 "user_{{$uuid_short}}"
        def _replace(match: re.Match[str]) -> str:
            found, value = self._resolve_expression(match.group(1))
            if found:
                return str(value)
            return match.group(0)  # 找不到变量或函数调用非法时原样保留

        return PLACEHOLDER_PATTERN.sub(_replace, text)