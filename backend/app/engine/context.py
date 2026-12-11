import re
from typing import Any

# 匹配 {{变量名}}，允许大括号里面带空格，例如 {{token}} 或 {{ token }}
VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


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

    # ---------- 第 3 块：正则替换单个字符串 ----------

    def _render_str(self, text: str) -> Any:
        """纯占位符保留原类型，嵌入式占位符转字符串拼接。"""
        # 情况 1：整个字符串就是一个变量，例如 "{{uid}}"
        full_match = VAR_PATTERN.fullmatch(text)
        if full_match:
            var_name = full_match.group(1)
            if self.has(var_name):
                return self.get(var_name)
            return text

        # 情况 2：变量嵌在字符串里面，例如 "Bearer {{token}}"
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            if self.has(var_name):
                return str(self.get(var_name))
            return match.group(0)  # 找不到变量就原样保留 "{{xxx}}"

        return VAR_PATTERN.sub(_replace, text)