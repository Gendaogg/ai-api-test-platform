from dataclasses import dataclass, field
import heapq
import re
from typing import Any

from app.engine.context import PLACEHOLDER_PATTERN, VAR_PATTERN
from app.engine.functions import FUNC_EXPR_PATTERN, _split_raw_args

_IDENT_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_VAR_ACCEPTING_FUNCS = {"md5", "sha256", "base64", "hmac_sha256"}


@dataclass
class CaseLineageInput:
    """血缘静态分析的纯 Python 用例输入结构（与 ORM 零耦合）。"""

    case_id: int
    case_name: str
    order_index: int
    path: str = ""
    headers: dict[str, Any] = field(default_factory=dict)
    path_params: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    body: Any = field(default_factory=dict)
    extractors: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)


def _extract_consumed_vars_from_str(
    text: str,
    known_var_pool: set[str],
    out: list[str],
) -> None:
    for match in PLACEHOLDER_PATTERN.finditer(text):
        expr = match.group(1)
        if not expr.startswith("$"):
            if expr not in out:
                out.append(expr)
            continue

        # 扫描内置函数参数里未加引号的变量引用（如 {{$hmac_sha256(api_secret, token)}}）
        fn_match = FUNC_EXPR_PATTERN.fullmatch(expr)
        if not fn_match:
            continue
        fn_name = fn_match.group(1)
        raw_args = fn_match.group(2)
        if not raw_args or not raw_args.strip():
            continue
        try:
            tokens = _split_raw_args(raw_args)
        except ValueError:
            continue
        for token_text, is_quoted in tokens:
            if is_quoted or not _IDENT_RE.fullmatch(token_text):
                continue
            if fn_name in _VAR_ACCEPTING_FUNCS or token_text in known_var_pool:
                if token_text not in out:
                    out.append(token_text)


def _collect_consumed_vars(
    data: Any,
    known_var_pool: set[str],
    out: list[str],
) -> None:
    if isinstance(data, str):
        _extract_consumed_vars_from_str(data, known_var_pool, out)
    elif isinstance(data, dict):
        for val in data.values():
            _collect_consumed_vars(val, known_var_pool, out)
    elif isinstance(data, list):
        for item in data:
            _collect_consumed_vars(item, known_var_pool, out)


def _collect_case_consumed_vars(
    case_item: CaseLineageInput,
    known_var_pool: set[str],
) -> list[str]:
    """收集单条用例真正需要外部提供的变量（排除本地 path_params 覆盖及本步 _req_* 回显变量）。"""
    consumed: list[str] = []
    local_path_keys = (
        {str(k).strip() for k in case_item.path_params.keys() if str(k).strip()}
        if isinstance(case_item.path_params, dict)
        else set()
    )

    if isinstance(case_item.path_params, dict) and case_item.path_params:
        _collect_consumed_vars(case_item.path_params, known_var_pool, consumed)

    path_vars: list[str] = []
    _collect_consumed_vars(case_item.path, known_var_pool, path_vars)
    for var in path_vars:
        if var not in local_path_keys and var not in consumed:
            consumed.append(var)

    _collect_consumed_vars(case_item.headers, known_var_pool, consumed)
    _collect_consumed_vars(case_item.params, known_var_pool, consumed)
    _collect_consumed_vars(case_item.body, known_var_pool, consumed)

    assertion_vars: list[str] = []
    for rule in case_item.assertions or []:
        if isinstance(rule, dict):
            _collect_consumed_vars(rule.get("expected"), known_var_pool, assertion_vars)
    for var in assertion_vars:
        if not var.startswith("_req_") and var not in consumed:
            consumed.append(var)
    return consumed


def extract_case_produced_vars(extractors: list[dict[str, Any]] | None) -> list[str]:
    """提取单条用例声明产出的变量名列表（去重保序）。"""
    produced: list[str] = []
    for ext in extractors or []:
        if not isinstance(ext, dict):
            continue
        name = str(ext.get("var_name") or "").strip()
        if name and name not in produced:
            produced.append(name)
    return produced


def analyze_case_lineage(
    cases: list[CaseLineageInput],
    env_var_names: set[str] | list[str] | None = None,
) -> dict[str, Any]:
    """对一组用例执行变量血缘静态分析、断链/乱序检测与稳定拓扑排序（Kahn + 最小堆）。"""
    env_vars = {str(v).strip() for v in (env_var_names or []) if str(v).strip()}
    ordered_cases = sorted(cases, key=lambda c: (c.order_index, c.case_id))

    # 预收集所有已知变量名（环境变量 + 全部用例提取变量），辅助识别函数参数变量引用
    produced_by_case: dict[int, list[str]] = {}
    all_producers_by_var: dict[str, list[CaseLineageInput]] = {}
    for c in ordered_cases:
        p_vars = extract_case_produced_vars(c.extractors)
        produced_by_case[c.case_id] = p_vars
        for v in p_vars:
            all_producers_by_var.setdefault(v, []).append(c)

    known_var_pool = env_vars | set(all_producers_by_var.keys())

    # 提取每条用例消费的变量
    consumed_by_case: dict[int, list[str]] = {}
    for c in ordered_cases:
        consumed_by_case[c.case_id] = _collect_case_consumed_vars(c, known_var_pool)

    # 1. 按当前顺序模拟变量可用性，收集依赖边与断链/乱序告警
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    available_from: dict[str, tuple[int | None, str]] = {v: (None, "环境变量") for v in env_vars}

    for c in ordered_cases:
        p_vars = produced_by_case[c.case_id]
        c_vars = consumed_by_case[c.case_id]

        nodes.append(
            {
                "case_id": c.case_id,
                "case_name": c.case_name,
                "order_index": c.order_index,
                "produced_vars": p_vars,
                "consumed_vars": c_vars,
            }
        )

        for var in c_vars:
            if var in available_from:
                prod_id, prod_label = available_from[var]
                edges.append(
                    {
                        "from_case_id": prod_id,
                        "from_label": prod_label,
                        "to_case_id": c.case_id,
                        "to_case_name": c.case_name,
                        "var_name": var,
                        "status": "ok",
                    }
                )
                continue

            # 判断是“排在后面的用例提取了该变量（顺序倒置）”还是“完全缺失生产者（断链）”
            later_producers = [
                prod for prod in all_producers_by_var.get(var, []) if prod.case_id != c.case_id
            ]
            if later_producers:
                first_prod = later_producers[0]
                edges.append(
                    {
                        "from_case_id": first_prod.case_id,
                        "from_label": first_prod.case_name,
                        "to_case_id": c.case_id,
                        "to_case_name": c.case_name,
                        "var_name": var,
                        "status": "order_violation",
                    }
                )
                issues.append(
                    {
                        "severity": "error",
                        "issue_type": "order_violation",
                        "case_id": c.case_id,
                        "case_name": c.case_name,
                        "var_name": var,
                        "producer_case_id": first_prod.case_id,
                        "producer_case_name": first_prod.case_name,
                        "message": (
                            f"用例「{c.case_name}」引用了 {{{{{var}}}}}，"
                            f"但该变量由排在后面的用例「{first_prod.case_name}」提取，请调整执行顺序"
                        ),
                    }
                )
            else:
                issues.append(
                    {
                        "severity": "error",
                        "issue_type": "missing_producer",
                        "case_id": c.case_id,
                        "case_name": c.case_name,
                        "var_name": var,
                        "producer_case_id": None,
                        "producer_case_name": None,
                        "message": (
                            f"用例「{c.case_name}」引用了 {{{{{var}}}}}，"
                            "但当前环境变量与所有用例提取器中均未定义该变量"
                        ),
                    }
                )

        # 本用例执行完毕后，将提取变量写入上下文供后续用例使用
        for var in p_vars:
            available_from[var] = (c.case_id, c.case_name)

    # 2. 基于 Kahn 算法 + 最小堆生成稳定拓扑排序建议
    case_by_id = {c.case_id: c for c in ordered_cases}
    rank_key = {c.case_id: (c.order_index, idx, c.case_id) for idx, c in enumerate(ordered_cases)}

    adjacency: dict[int, set[int]] = {c.case_id: set() for c in ordered_cases}
    in_degree: dict[int, int] = {c.case_id: 0 for c in ordered_cases}

    for c in ordered_cases:
        for var in consumed_by_case[c.case_id]:
            # 环境变量已满足的变量不需要强制拉前其他用例
            if var in env_vars:
                continue
            candidates = [
                prod for prod in all_producers_by_var.get(var, []) if prod.case_id != c.case_id
            ]
            if not candidates:
                continue
            # 取顺序最靠前的生产者建立依赖边 producer -> consumer
            producer = candidates[0]
            if c.case_id not in adjacency[producer.case_id]:
                adjacency[producer.case_id].add(c.case_id)
                in_degree[c.case_id] += 1

    heap: list[tuple[tuple[int, int, int], int]] = [
        (rank_key[cid], cid) for cid, deg in in_degree.items() if deg == 0
    ]
    heapq.heapify(heap)

    topo_ids: list[int] = []
    while heap:
        _, curr = heapq.heappop(heap)
        topo_ids.append(curr)
        for nxt in adjacency[curr]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, (rank_key[nxt], nxt))

    has_cycle = len(topo_ids) < len(ordered_cases)
    cycle_case_ids: list[int] = []
    if has_cycle:
        placed = set(topo_ids)
        for c in ordered_cases:
            if c.case_id not in placed:
                cycle_case_ids.append(c.case_id)
                topo_ids.append(c.case_id)
        issues.append(
            {
                "severity": "error",
                "issue_type": "cycle",
                "case_id": cycle_case_ids[0],
                "case_name": case_by_id[cycle_case_ids[0]].case_name,
                "var_name": "",
                "producer_case_id": None,
                "producer_case_name": None,
                "message": (
                    "检测到循环变量依赖，涉及用例："
                    + " -> ".join(case_by_id[cid].case_name for cid in cycle_case_ids)
                ),
            }
        )

    current_ids = [c.case_id for c in ordered_cases]
    needs_reorder = topo_ids != current_ids

    suggested_order = [
        {
            "case_id": cid,
            "case_name": case_by_id[cid].case_name,
            "old_order_index": case_by_id[cid].order_index,
            "suggested_order_index": (idx + 1) * 10,
        }
        for idx, cid in enumerate(topo_ids)
    ]

    return {
        "env_var_names": sorted(env_vars),
        "total_cases": len(ordered_cases),
        "issue_count": len(issues),
        "has_cycle": has_cycle,
        "needs_reorder": needs_reorder,
        "nodes": nodes,
        "edges": edges,
        "issues": issues,
        "suggested_order": suggested_order,
    }


def resolve_upstream_dependency_chain(
    target_case: CaseLineageInput,
    candidate_cases: list[CaseLineageInput],
    env_var_names: set[str] | list[str] | None = None,
) -> list[int]:
    """基于变量血缘递归解析某条目标用例所需的前置依赖用例 ID 列表（按执行拓扑序返回）。

    - 环境变量已提供的变量不会拉取额外前置用例；
    - 遇到多个生产者时，按 (order_index, case_id) 优先选取排在最前的生产者；
    - 遇到循环依赖时自动防环剪枝，保证稳定终止。
    """
    env_vars = {str(v).strip() for v in (env_var_names or []) if str(v).strip()}
    ordered = sorted(candidate_cases, key=lambda c: (c.order_index, c.case_id))

    producers_by_var: dict[str, list[CaseLineageInput]] = {}
    case_by_id: dict[int, CaseLineageInput] = {}
    for c in ordered:
        case_by_id[c.case_id] = c
        for v in extract_case_produced_vars(c.extractors):
            producers_by_var.setdefault(v, []).append(c)

    known_var_pool = env_vars | set(producers_by_var.keys())

    def _consumed_of(case_item: CaseLineageInput) -> list[str]:
        return _collect_case_consumed_vars(case_item, known_var_pool)

    visited: set[int] = {target_case.case_id}
    in_stack: set[int] = {target_case.case_id}
    dep_order: list[int] = []

    def _dfs(current: CaseLineageInput) -> None:
        for var in _consumed_of(current):
            if var in env_vars:
                continue
            candidates = [
                prod
                for prod in producers_by_var.get(var, [])
                if prod.case_id != current.case_id and prod.case_id != target_case.case_id
            ]
            if not candidates:
                continue
            producer = candidates[0]
            if producer.case_id in in_stack:
                continue
            if producer.case_id not in visited:
                visited.add(producer.case_id)
                in_stack.add(producer.case_id)
                _dfs(producer)
                in_stack.remove(producer.case_id)
                dep_order.append(producer.case_id)

    _dfs(target_case)
    return dep_order
