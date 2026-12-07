"""Safety primitives shared by the Perseverance workflow engine.

Security posture for this prototype:
- No arbitrary Python execution. Code nodes evaluate a small, audited expression subset.
- File nodes are confined to the project data directory.
- Workflow graphs are validated for unknown node types, dangling edges and cycles.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any


class ValidationError(ValueError):
    """Raised when a workflow or expression is rejected."""


class UnsafeExpression(ValueError):
    """Raised when an expression steps outside the sandbox."""


MAX_NODES = 120
MAX_EDGES = 300
MAX_AST_NODES = 220

SAFE_FUNCTIONS = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "round": round,
    "set": set,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
}

SAFE_STRING_METHODS = {"lower", "upper", "strip", "title", "capitalize", "startswith", "endswith", "replace", "split"}
SAFE_DICT_METHODS = {"get", "keys", "values", "items"}


def _check_size(value: Any, depth: int = 0) -> Any:
    """Keep expression results JSON-sized and serializable."""
    if depth > 8:
        raise UnsafeExpression("Expression result is nested too deeply")
    if isinstance(value, (str, bytes)):
        if len(value) > 200_000:
            raise UnsafeExpression("Expression result is too large")
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        if len(value) > 5_000:
            raise UnsafeExpression("Expression returned too many dictionary entries")
        return {str(k): _check_size(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset, range)):
        items = list(value)
        if len(items) > 5_000:
            raise UnsafeExpression("Expression returned too many items")
        return [_check_size(v, depth + 1) for v in items]
    raise UnsafeExpression(f"Expression returned an unsupported value: {type(value).__name__}")


def _safe_attribute(value: Any, attr: str) -> Any:
    if attr.startswith("_"):
        raise UnsafeExpression("Private attributes are not available")
    if isinstance(value, dict) and attr in SAFE_DICT_METHODS:
        return getattr(value, attr)
    if isinstance(value, str) and attr in SAFE_STRING_METHODS:
        return getattr(value, attr)
    raise UnsafeExpression(f"Attribute .{attr} is not allowed in the expression sandbox")


def _eval(node: ast.AST, context: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id.startswith("_") or node.id not in context:
            raise UnsafeExpression(f"Unknown name: {node.id}")
        return context[node.id]
    if isinstance(node, ast.List):
        return [_eval(item, context) for item in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_eval(item, context) for item in node.elts)
    if isinstance(node, ast.Set):
        return set(_eval(item, context) for item in node.elts)
    if isinstance(node, ast.Dict):
        return {_eval(k, context): _eval(v, context) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp):
        value = _eval(node.operand, context)
        if isinstance(node.op, ast.Not):
            return not value
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        raise UnsafeExpression("Unsupported unary operator")
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            value: Any = True
            for item in node.values:
                value = _eval(item, context)
                if not value:
                    return value
            return value
        value = False
        for item in node.values:
            value = _eval(item, context)
            if value:
                return value
        return value
    if isinstance(node, ast.BinOp):
        left = _eval(node.left, context)
        right = _eval(node.right, context)
        try:
            if isinstance(node.op, ast.Add):
                result = left + right
            elif isinstance(node.op, ast.Sub):
                result = left - right
            elif isinstance(node.op, ast.Mult):
                result = left * right
            elif isinstance(node.op, ast.Div):
                result = left / right
            elif isinstance(node.op, ast.FloorDiv):
                result = left // right
            elif isinstance(node.op, ast.Mod):
                result = left % right
            elif isinstance(node.op, ast.Pow):
                if not isinstance(right, (int, float)) or abs(right) > 10:
                    raise UnsafeExpression("Exponent is limited to 10")
                result = left ** right
            else:
                raise UnsafeExpression("Unsupported binary operator")
        except UnsafeExpression:
            raise
        except Exception as exc:
            raise UnsafeExpression(f"Could not evaluate arithmetic: {exc}") from exc
        return result
    if isinstance(node, ast.Compare):
        left = _eval(node.left, context)
        for operator, comparator in zip(node.ops, node.comparators):
            right = _eval(comparator, context)
            try:
                if isinstance(operator, ast.Eq):
                    ok = left == right
                elif isinstance(operator, ast.NotEq):
                    ok = left != right
                elif isinstance(operator, ast.Lt):
                    ok = left < right
                elif isinstance(operator, ast.LtE):
                    ok = left <= right
                elif isinstance(operator, ast.Gt):
                    ok = left > right
                elif isinstance(operator, ast.GtE):
                    ok = left >= right
                elif isinstance(operator, ast.In):
                    ok = left in right
                elif isinstance(operator, ast.NotIn):
                    ok = left not in right
                elif isinstance(operator, ast.Is):
                    ok = left is right
                elif isinstance(operator, ast.IsNot):
                    ok = left is not right
                else:
                    raise UnsafeExpression("Unsupported comparison")
            except Exception as exc:
                raise UnsafeExpression(f"Could not compare values: {exc}") from exc
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body, context) if _eval(node.test, context) else _eval(node.orelse, context)
    if isinstance(node, ast.Subscript):
        value = _eval(node.value, context)
        key = _eval(node.slice, context)
        try:
            return value[key]
        except Exception as exc:
            raise UnsafeExpression(f"Could not read index {key!r}: {exc}") from exc
    if isinstance(node, ast.Slice):
        return slice(
            _eval(node.lower, context) if node.lower else None,
            _eval(node.upper, context) if node.upper else None,
            _eval(node.step, context) if node.step else None,
        )
    if isinstance(node, ast.Attribute):
        return _safe_attribute(_eval(node.value, context), node.attr)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            if node.func.id not in SAFE_FUNCTIONS:
                raise UnsafeExpression(f"Function {node.func.id} is not allowed")
            fn = SAFE_FUNCTIONS[node.func.id]
        elif isinstance(node.func, ast.Attribute):
            fn = _safe_attribute(_eval(node.func.value, context), node.func.attr)
        else:
            raise UnsafeExpression("Only whitelisted function calls are allowed")
        args = [_eval(arg, context) for arg in node.args]
        kwargs = {kw.arg: _eval(kw.value, context) for kw in node.keywords if kw.arg}
        return _check_size(fn(*args, **kwargs))
    raise UnsafeExpression(f"Unsupported expression syntax: {type(node).__name__}")


def safe_eval(expression: str, context: dict[str, Any]) -> Any:
    """Evaluate a constrained expression without exec/eval."""
    if not isinstance(expression, str) or not expression.strip():
        raise UnsafeExpression("Expression is empty")
    if len(expression) > 2_000:
        raise UnsafeExpression("Expression is too long")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise UnsafeExpression(f"Invalid expression: {exc.msg}") from exc
    if len(list(ast.walk(tree))) > MAX_AST_NODES:
        raise UnsafeExpression("Expression is too complex")
    return _check_size(_eval(tree.body, context))


def deep_get(value: Any, path: str, default: Any = None) -> Any:
    """Read a dotted/indexed path such as rows[0].amount."""
    if not path:
        return value
    tokens: list[Any] = []
    for chunk in str(path).split("."):
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)(.*)$", chunk)
        if not match:
            return default
        tokens.append(match.group(1))
        remainder = match.group(2)
        for index in re.findall(r"\[([^\]]+)\]", remainder):
            tokens.append(int(index) if index.isdigit() else index.strip("\"\'"))
    current = value
    try:
        for token in tokens:
            current = current[token]
        return current
    except (KeyError, IndexError, TypeError):
        return default


def render_template(template: str, context: dict[str, Any]) -> Any:
    """Resolve {{name.path}} placeholders, returning native types for a single placeholder."""
    if not isinstance(template, str):
        return template
    matches = list(re.finditer(r"{{\s*([^{}]+?)\s*}}", template))
    if len(matches) == 1 and matches[0].span() == (0, len(template)):
        return deep_get(context, matches[0].group(1).strip(), "")
    def replace(match: re.Match) -> str:
        value = deep_get(context, match.group(1).strip(), "")
        if isinstance(value, (dict, list)):
            return json.dumps(value, indent=2, ensure_ascii=False)
        return "" if value is None else str(value)
    return re.sub(r"{{\s*([^{}]+?)\s*}}", replace, template)


def safe_join(base: Path, relative: str) -> Path:
    """Resolve a path below base, refusing traversal and absolute escapes."""
    if not relative or not str(relative).strip():
        raise ValidationError("A file path is required")
    candidate = (base / str(relative).strip().lstrip("/\\")).resolve()
    root = base.resolve()
    if candidate != root and root not in candidate.parents:
        raise ValidationError("File path escapes the Perseverance data directory")
    return candidate


def topological_cycle(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[str] | None:
    graph: dict[str, list[str]] = {str(n.get("id")): [] for n in nodes}
    for edge in edges:
        source, target = str(edge.get("source")), str(edge.get("target"))
        if source in graph and target in graph:
            graph[source].append(target)
    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []

    def visit(node_id: str) -> list[str] | None:
        if node_id in visiting:
            start = stack.index(node_id) if node_id in stack else 0
            return stack[start:] + [node_id]
        if node_id in visited:
            return None
        visiting.add(node_id)
        stack.append(node_id)
        for child in graph.get(node_id, []):
            found = visit(child)
            if found:
                return found
        stack.pop()
        visiting.remove(node_id)
        visited.add(node_id)
        return None

    for node_id in graph:
        found = visit(node_id)
        if found:
            return found
    return None


def validate_workflow(workflow: dict[str, Any], require_trigger: bool = False) -> dict[str, Any]:
    """Normalize and validate a workflow document."""
    if not isinstance(workflow, dict):
        raise ValidationError("Workflow must be an object")
    nodes = workflow.get("nodes")
    edges = workflow.get("edges", [])
    if not isinstance(nodes, list) or not nodes:
        raise ValidationError("A workflow needs at least one node")
    if len(nodes) > MAX_NODES:
        raise ValidationError(f"Workflows are limited to {MAX_NODES} nodes")
    if not isinstance(edges, list) or len(edges) > MAX_EDGES:
        raise ValidationError(f"Workflows are limited to {MAX_EDGES} connections")
    from .templates import NODE_TYPE_MAP
    seen: set[str] = set()
    clean_nodes: list[dict[str, Any]] = []
    for raw in nodes:
        if not isinstance(raw, dict):
            raise ValidationError("Every node must be an object")
        node_id = str(raw.get("id", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", node_id):
            raise ValidationError(f"Invalid node id: {node_id!r}")
        if node_id in seen:
            raise ValidationError(f"Duplicate node id: {node_id}")
        seen.add(node_id)
        node_type = str(raw.get("type", ""))
        if node_type not in NODE_TYPE_MAP:
            raise ValidationError(f"Unknown node type: {node_type}")
        title = str(raw.get("title") or NODE_TYPE_MAP[node_type]["label"]).strip()[:120]
        config = raw.get("config", {})
        if not isinstance(config, dict):
            raise ValidationError(f"Config for {node_id} must be an object")
        try:
            json.dumps(config)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"Config for {node_id} is not serializable") from exc
        clean_nodes.append({
            "id": node_id,
            "type": node_type,
            "title": title,
            "x": float(raw.get("x", 0)),
            "y": float(raw.get("y", 0)),
            "config": config,
        })
    clean_edges: list[dict[str, Any]] = []
    pairs: set[tuple[str, str, str]] = set()
    for index, raw in enumerate(edges):
        if not isinstance(raw, dict):
            raise ValidationError("Every edge must be an object")
        source = str(raw.get("source", ""))
        target = str(raw.get("target", ""))
        if source not in seen or target not in seen:
            raise ValidationError(f"Connection {index + 1} references a missing node")
        if source == target:
            raise ValidationError("A node cannot connect to itself")
        source_handle = str(raw.get("sourceHandle") or "out")
        key = (source, target, source_handle)
        if key in pairs:
            raise ValidationError("Duplicate connection")
        pairs.add(key)
        clean_edges.append({
            "id": str(raw.get("id") or f"edge-{index + 1}"),
            "source": source,
            "target": target,
            "sourceHandle": source_handle,
            "targetHandle": str(raw.get("targetHandle") or "in"),
        })
    cycle = topological_cycle(clean_nodes, clean_edges)
    if cycle:
        raise ValidationError("Workflow contains a cycle: " + " → ".join(cycle))
    if require_trigger and not any(node["type"] == "trigger" for node in clean_nodes):
        raise ValidationError("Add a Trigger node before running this workflow")
    clean = {
        **{k: v for k, v in workflow.items() if k not in {"nodes", "edges"}},
        "nodes": clean_nodes,
        "edges": clean_edges,
    }
    clean["name"] = str(clean.get("name") or "Untitled workflow").strip()[:120]
    clean["description"] = str(clean.get("description") or "").strip()[:1000]
    return clean
