import base64
from dataclasses import dataclass, field
import json
import re
import shlex
from typing import Any
from urllib.parse import parse_qsl, urlsplit

SUPPORTED_HTTP_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}

# 将 Bash ANSI-C 引号 $'...' 转换为普通单引号字面量，便于 shlex 解析 Chrome Copy as cURL
_ANSI_C_QUOTE_RE = re.compile(r"\$'((?:\\.|[^'\\])*)'")


@dataclass
class ParsedCurlRequest:
    """从 cURL 命令解析出的标准化接口/用例信息（纯 Python，零框架耦合）。"""

    method: str
    url: str
    base_url: str
    path: str
    headers: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body_type: str = "json"  # "json" | "form" | "multipart" | "raw"
    body: Any = field(default_factory=dict)
    suggested_name: str = ""


def _decode_ansi_c_quotes(cmd: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        unescaped = (
            inner.replace("\\n", "\n")
            .replace("\\r", "\r")
            .replace("\\t", "\t")
            .replace("\\'", "'")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )
        return "'" + unescaped.replace("'", "'\"'\"'") + "'"

    return _ANSI_C_QUOTE_RE.sub(_replace, cmd)


def _normalize_curl_text(raw_curl: str) -> str:
    text = (raw_curl or "").strip()
    if not text:
        raise ValueError("cURL 命令不能为空")
    # 合并 Shell / PowerShell 常见折行续行符（\ + 换行 或 ^ + 换行）
    text = re.sub(r"\\\r?\n\s*", " ", text)
    text = re.sub(r"\^\r?\n\s*", " ", text)
    text = _decode_ansi_c_quotes(text)
    return text.strip()


def _parse_kv_pairs(chunks: list[str]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for chunk in chunks:
        for k, v in parse_qsl(chunk, keep_blank_values=True):
            if k in merged:
                if isinstance(merged[k], list):
                    merged[k].append(v)
                else:
                    merged[k] = [merged[k], v]
            else:
                merged[k] = v
    return merged


def _header_value_ci(headers: dict[str, str], name: str) -> str:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return ""


def parse_curl_command(raw_curl: str) -> ParsedCurlRequest:
    """解析浏览器 DevTools / Postman / Swagger 复制的 cURL 命令。"""
    normalized = _normalize_curl_text(raw_curl)
    try:
        tokens = shlex.split(normalized, posix=True)
    except ValueError as exc:
        raise ValueError(f"cURL 命令引号语法解析失败：{exc}") from exc

    if not tokens:
        raise ValueError("cURL 命令不能为空")

    idx = 0
    if tokens[0].lower() in ("curl", "curl.exe"):
        idx = 1

    explicit_method: str | None = None
    force_get = False
    url: str | None = None
    headers: dict[str, str] = {}
    cookies: list[str] = []
    data_chunks: list[str] = []
    urlencoded_chunks: list[str] = []
    form_fields: list[str] = []
    basic_auth: str | None = None

    # 带 1 个参数但可安全忽略的 cURL 选项
    ignored_value_flags = {
        "-A",
        "--user-agent",
        "-e",
        "--referer",
        "-o",
        "--output",
        "-m",
        "--max-time",
        "--connect-timeout",
        "-x",
        "--proxy",
        "--resolve",
        "--cacert",
        "--cert",
        "--key",
    }

    n = len(tokens)
    while idx < n:
        tok = tokens[idx]

        def _next_val(flag: str) -> str:
            nonlocal idx
            if idx + 1 >= n:
                raise ValueError(f"cURL 参数 '{flag}' 缺少对应的值")
            idx += 1
            return tokens[idx]

        if tok in ("-X", "--request"):
            explicit_method = _next_val(tok).strip().upper()
        elif tok.startswith("-X") and len(tok) > 2:
            explicit_method = tok[2:].strip().upper()
        elif tok in ("-H", "--header"):
            raw_h = _next_val(tok)
            if ":" in raw_h:
                hk, hv = raw_h.split(":", 1)
                hk = hk.strip()
                if hk:
                    headers[hk] = hv.strip()
        elif tok in ("-b", "--cookie"):
            cookie_val = _next_val(tok).strip()
            if cookie_val:
                cookies.append(cookie_val)
        elif tok in ("-u", "--user"):
            basic_auth = _next_val(tok)
        elif tok in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii"):
            data_chunks.append(_next_val(tok))
        elif tok == "--data-urlencode":
            urlencoded_chunks.append(_next_val(tok))
        elif tok in ("-F", "--form", "--form-string"):
            form_fields.append(_next_val(tok))
        elif tok in ("-G", "--get"):
            force_get = True
        elif tok == "--url":
            url = _next_val(tok).strip()
        elif tok in ignored_value_flags:
            _next_val(tok)
        elif tok.startswith("--"):
            # 支持 --request=POST / --header=... / --data-raw=... 等等号写法
            if "=" in tok:
                flag_name, flag_val = tok.split("=", 1)
                if flag_name == "--request":
                    explicit_method = flag_val.strip().upper()
                elif flag_name == "--header" and ":" in flag_val:
                    hk, hv = flag_val.split(":", 1)
                    if hk.strip():
                        headers[hk.strip()] = hv.strip()
                elif flag_name in ("--data", "--data-raw", "--data-binary", "--data-ascii"):
                    data_chunks.append(flag_val)
                elif flag_name == "--data-urlencode":
                    urlencoded_chunks.append(flag_val)
                elif flag_name in ("--form", "--form-string"):
                    form_fields.append(flag_val)
                elif flag_name == "--url":
                    url = flag_val.strip()
                elif flag_name == "--cookie" and flag_val.strip():
                    cookies.append(flag_val.strip())
                elif flag_name == "--user":
                    basic_auth = flag_val
            # 无参数布尔 flag（如 --compressed / --location / --insecure）直接跳过
        elif tok.startswith("-"):
            # 无参数短 flag（如 -s, -S, -i, -k, -L, -v）直接跳过
            pass
        else:
            if url is None:
                url = tok.strip()
        idx += 1

    if not url:
        raise ValueError("未能从 cURL 命令中识别出目标 URL")

    if not re.match(r"^https?://", url, flags=re.IGNORECASE):
        if url.startswith("/"):
            parsed_url = urlsplit(f"http://localhost{url}")
            base_url = ""
        else:
            parsed_url = urlsplit(f"http://{url}")
            base_url = f"{parsed_url.scheme}://{parsed_url.netloc}" if parsed_url.netloc else ""
    else:
        parsed_url = urlsplit(url)
        base_url = f"{parsed_url.scheme}://{parsed_url.netloc}" if parsed_url.netloc else ""

    path = parsed_url.path or "/"
    params: dict[str, Any] = {}
    if parsed_url.query:
        params.update(_parse_kv_pairs([parsed_url.query]))

    # 合并 Cookie 与 Basic Auth
    if cookies:
        existing_cookie_key = next((k for k in headers if k.lower() == "cookie"), None)
        merged_cookie = "; ".join(cookies)
        if existing_cookie_key:
            headers[existing_cookie_key] = f"{headers[existing_cookie_key]}; {merged_cookie}"
        else:
            headers["Cookie"] = merged_cookie

    if basic_auth is not None and not _header_value_ci(headers, "authorization"):
        encoded = base64.b64encode(basic_auth.encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"

    # 判定最终 HTTP 方法
    has_payload = bool(data_chunks or urlencoded_chunks or form_fields)
    if force_get:
        method = "GET"
    elif explicit_method:
        method = explicit_method
    elif has_payload:
        method = "POST"
    else:
        method = "GET"

    if method not in SUPPORTED_HTTP_METHODS:
        raise ValueError(f"不支持的 HTTP 方法：{method}")

    # 解析请求体与 body_type
    content_type = _header_value_ci(headers, "content-type").lower()
    body_type = "json"
    body: Any = {}

    if force_get and (data_chunks or urlencoded_chunks):
        params.update(_parse_kv_pairs(data_chunks + urlencoded_chunks))
    elif form_fields:
        body_type = "multipart"
        multipart_body: dict[str, Any] = {}
        for item in form_fields:
            if "=" in item:
                fk, fv = item.split("=", 1)
                fk = fk.strip()
                fv = fv.strip()
                if fv.startswith("@"):
                    filename = fv[1:].split(";", 1)[0].rsplit("/", 1)[-1] or "upload.bin"
                    multipart_body[fk] = {
                        "filename": filename,
                        "content": "",
                        "content_type": "application/octet-stream",
                    }
                else:
                    multipart_body[fk] = fv
        body = multipart_body
    elif urlencoded_chunks and not data_chunks:
        body_type = "form"
        body = _parse_kv_pairs(urlencoded_chunks)
    elif data_chunks or urlencoded_chunks:
        all_chunks = data_chunks + urlencoded_chunks
        joined = "&".join(all_chunks) if len(all_chunks) > 1 else all_chunks[0]
        if "application/x-www-form-urlencoded" in content_type:
            body_type = "form"
            body = _parse_kv_pairs(all_chunks)
        else:
            try:
                parsed_json = json.loads(joined)
                body_type = "json"
                body = parsed_json
            except json.JSONDecodeError:
                if (
                    "json" not in content_type
                    and "=" in joined
                    and not joined.lstrip().startswith(("<", "{", "["))
                ):
                    body_type = "form"
                    body = _parse_kv_pairs(all_chunks)
                else:
                    body_type = "raw"
                    body = joined

    # 清理浏览器自动携带的冗余传输头（避免干扰服务端或显得杂乱）
    noisy_headers = {"content-length", "host", "connection", "accept-encoding"}
    cleaned_headers = {
        k: v for k, v in headers.items() if k.lower() not in noisy_headers
    }

    suggested_name = f"{method} {path}"[:150]
    return ParsedCurlRequest(
        method=method,
        url=url,
        base_url=base_url,
        path=path,
        headers=cleaned_headers,
        params=params,
        body_type=body_type,
        body=body,
        suggested_name=suggested_name,
    )
