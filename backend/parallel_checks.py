"""Run opt-in, dependency-ready Testing nodes without parallel scheduler writes."""
from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
from time import monotonic_ns
from typing import Any, Generic, TypeVar


MAX_PARALLEL_CHECKS = 2
_Node = dict[str, Any]
_T = TypeVar("_T")


@dataclass(frozen=True)
class CheckOutcome(Generic[_T]):
    """A callback result/error with a worker-local monotonic interval."""

    node: _Node
    value: _T | None
    error: Exception | None
    started_ns: int
    finished_ns: int


def _is_input_local(config: Mapping[str, Any]) -> bool:
    # A Testing node's “outputs” context contains every committed node result,
    # so a read can create an implicit dependency not present in the graph.
    expressions = [str(config.get("expression") or "True")]
    raw_checks = config.get("checks") or []
    if isinstance(raw_checks, str):
        try:
            raw_checks = json.loads(raw_checks)
        except (ValueError, RecursionError):
            return False
    if isinstance(raw_checks, list):
        expressions.extend(
            str(check.get("expression") or "True")
            for check in raw_checks[:20]
            if isinstance(check, dict)
        )

    for expression in expressions:
        if len(expression) > 2_000:
            return False
        try:
            tree = ast.parse(expression, mode="eval")
        except (ValueError, SyntaxError, RecursionError):
            return False
        if any(isinstance(item, ast.Name) and item.id == "outputs" for item in ast.walk(tree)):
            return False
    return True


def _can_run_parallel(node: _Node) -> bool:
    if node.get("type") != "testing":
        return False
    config = node.get("config")
    return isinstance(config, Mapping) and config.get("parallel") is True and _is_input_local(config)


def ready_parallel_prefix(ready_nodes: Iterable[_Node]) -> list[_Node]:
    """Pick at most two contiguous safe active nodes in ready-queue order.

    Callers must supply graph-ready nodes only and terminate the iterable at
    the first inactive, already processed or otherwise ineligible queue entry.
    This helper does not move work past any earlier queue entry.
    """
    prefix: list[_Node] = []
    for node in ready_nodes:
        if not _can_run_parallel(node):
            break
        prefix.append(node)
        if len(prefix) == MAX_PARALLEL_CHECKS:
            break
    return prefix


def run_parallel_checks(nodes: Iterable[_Node], check: Callable[[_Node], _T]) -> list[CheckOutcome[_T]]:
    """Evaluate without scheduler mutation; return outcomes in input order.

    The caller must keep inputs/config/output snapshots stable until return.
    Only pure callbacks belong here. The scheduler owns all state, edge and
    event writes and must commit in the returned order.
    """
    batch = list(nodes)
    if not all(_can_run_parallel(node) for node in batch):
        raise ValueError("Parallel checks require opt-in, input-local Testing nodes")

    def evaluate(node: _Node) -> CheckOutcome[_T]:
        started = monotonic_ns()
        try:
            value = check(node)
        except Exception as error:
            return CheckOutcome(node, None, error, started, monotonic_ns())
        return CheckOutcome(node, value, None, started, monotonic_ns())

    if len(batch) < 2:
        return [evaluate(node) for node in batch]

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CHECKS, thread_name_prefix="workflow-check") as pool:
        return list(pool.map(evaluate, batch))
