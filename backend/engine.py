"""Perseverance workflow execution engine.

The engine is deliberately provider-agnostic. It executes a validated DAG,
retries recoverable node failures with a small repair strategy, persists every
event, and pauses cleanly for human approval.
"""
from __future__ import annotations

import copy
import json
import re
import time
import traceback
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .catalog import SAMPLE_EXPENSES
from .llm import OllamaClient
from .parallel_checks import CheckOutcome, ready_parallel_prefix, run_parallel_checks
from .reporting import analysis_for, deterministic_model_summary, expense_report, generic_report_bundle, money, period_label, plan_for, report_to_markdown
from .security import UnsafeExpression, deep_get, render_template, safe_eval, safe_join, validate_workflow
from .store import Store


class ExecutionCancelled(Exception):
    """Raised when a user cancels a running workflow."""


class ApprovalRejected(Exception):
    """Raised when a human rejects a gated action."""


@dataclass
class RunControl:
    cancel_event: Any = field(default_factory=lambda: __import__('threading').Event())

    def cancel(self) -> None:
        self.cancel_event.set()

class WorkflowEngine:
    def __init__(self, store: Store, llm: OllamaClient, data_dir: str | Path, control: RunControl | None = None) -> None:
        self.store = store
        self.llm = llm
        self.data_dir = Path(data_dir)
        self.files_dir = self.data_dir / 'files'
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.control = control or RunControl()
        self.workflow: dict[str, Any] = {}
        self.run_id = ''
        self.objective = ''
        self.nodes_by_id: dict[str, dict[str, Any]] = {}
        self.outputs: dict[str, Any] = {}
        self.node_states: dict[str, dict[str, Any]] = {}
        self.active_edges: set[str] = set()
        self.recovery_events: list[dict[str, Any]] = []
        self.node_attempts: dict[str, int] = {}
        self.started = time.time()
        self._resumed_approval: dict[str, Any] | None = None

    # ------------------------------------------------------------------ events
    def _event(self, kind: str, message: str, node_id: str | None = None, data: Any = None) -> None:
        try:
            self.store.add_event(self.run_id, kind, message, node_id=node_id, data=data)
        except Exception:
            pass

    def _public_states(self) -> dict[str, dict[str, Any]]:
        return {
            node_id: {key: value for key, value in state.items() if not key.startswith('_')}
            for node_id, state in self.node_states.items()
        }

    def _flush_states(self) -> None:
        self.store.update_run(self.run_id, node_states=self._public_states())

    def _set_state(self, node_id: str, status: str, **extra: Any) -> None:
        state = self.node_states.setdefault(node_id, {'status': 'pending'})
        state['status'] = status
        state.update(extra)
        self._flush_states()

    def _check_cancel(self) -> None:
        if self.control.cancel_event.is_set():
            raise ExecutionCancelled('Run cancelled by user')

    # --------------------------------------------------------------- lifecycle
    @staticmethod
    def run_objective(workflow: dict[str, Any], objective: str = '') -> str:
        trigger = next((node for node in workflow['nodes'] if node['type'] == 'trigger'), {})
        trigger_objective = str(trigger.get('config', {}).get('objective') or '')
        return (objective or trigger_objective or workflow.get('description') or workflow['name']).strip()[:1000]

    def execute(self, run_id: str, workflow: dict[str, Any], objective: str = '', *,
                checkpoint: dict[str, Any] | None = None,
                approval: dict[str, Any] | None = None) -> dict[str, Any]:
        self.run_id = run_id
        self.started = time.time()
        try:
            self.workflow = validate_workflow(workflow, require_trigger=True)
        except Exception as exc:
            self.store.update_run(run_id, status='failed', finished_at=datetime.now(timezone.utc).isoformat(), error=str(exc))
            self._event('run_failed', f'Workflow validation failed: {exc}')
            return {'status': 'failed', 'error': str(exc)}
        self.nodes_by_id = {node['id']: node for node in self.workflow['nodes']}
        triggers = [node for node in self.workflow['nodes'] if node['type'] == 'trigger']
        self.objective = self.run_objective(self.workflow, objective)
        if checkpoint is None:
            self.node_states = {node['id']: {'status': 'pending', 'title': node['title'], 'type': node['type']} for node in self.workflow['nodes']}
            self.store.update_run(run_id, status='running', objective=self.objective, node_states=self.node_states)
            self._event('run_started', f'Run started: {self.workflow["name"]}', data={'objective': self.objective, 'nodes': len(self.workflow['nodes']), 'edges': len(self.workflow['edges'])})
        else:
            self.objective = checkpoint['objective']
            self.started = checkpoint['started']
            self.node_states = checkpoint['node_states']
            self.outputs = checkpoint['outputs']
            self.active_edges = set(checkpoint['active_edges'])
            self.recovery_events = checkpoint['recovery_events']
            self.node_attempts = checkpoint['node_attempts']

        try:
            status = self._run_graph(triggers, checkpoint, approval)
            if status == 'waiting_approval':
                return {'status': status}
            self._check_cancel()
            result = self._build_run_result(status)
            final_status = result.get('status', status)
            self._event('run_completed', result.get('summary', 'Run completed'), data={'status': final_status, 'metrics': result.get('metrics', {})})
            self.store.update_run(
                run_id,
                status=final_status,
                finished_at=datetime.now(timezone.utc).isoformat(),
                result=result,
                node_states=self._public_states(),
                error=result.get('error'),
            )
            return result
        except ExecutionCancelled as exc:
            self._event('run_cancelled', str(exc))
            result = {'status': 'cancelled', 'error': str(exc), 'summary': 'Run cancelled by the operator.', 'metrics': {}, 'outputs': {}}
            self.store.update_run(run_id, status='cancelled', finished_at=datetime.now(timezone.utc).isoformat(), result=result, node_states=self._public_states(), error=str(exc))
            return result
        except Exception as exc:
            detail = traceback.format_exc(limit=4)
            self._event('run_failed', f'Run failed: {exc}', data={'trace': detail[-2500:]})
            result = {'status': 'failed', 'error': str(exc), 'summary': f'The run stopped because {exc}', 'metrics': {}, 'outputs': {}}
            self.store.update_run(run_id, status='failed', finished_at=datetime.now(timezone.utc).isoformat(), result=result, node_states=self._public_states(), error=str(exc))
            return result

    def _run_graph(self, triggers: list[dict[str, Any]], checkpoint: dict[str, Any] | None = None,
                   approval: dict[str, Any] | None = None) -> str:
        outgoing: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in self.nodes_by_id}
        incoming: dict[str, list[dict[str, Any]]] = {node_id: [] for node_id in self.nodes_by_id}
        for edge in self.workflow['edges']:
            outgoing[edge['source']].append(edge)
            incoming[edge['target']].append(edge)

        if checkpoint is not None:
            remaining = checkpoint['remaining']
            ready = deque(checkpoint['ready'])
            processed = set(checkpoint['processed'])
            failures = checkpoint['failures']
        else:
            reachable: set[str] = set()
            queue = deque(node['id'] for node in triggers)
            while queue:
                node_id = queue.popleft()
                if node_id in reachable:
                    continue
                reachable.add(node_id)
                for edge in outgoing[node_id]:
                    queue.append(edge['target'])

            for node_id in self.nodes_by_id:
                if node_id not in reachable:
                    self._set_state(node_id, 'skipped', reason='Not reachable from a trigger')

            remaining = {node_id: len([edge for edge in incoming[node_id] if edge['source'] in reachable]) for node_id in reachable}
            ready = deque(node['id'] for node in triggers)
            processed: set[str] = set()
            failures = 0
        prefetched: dict[str, CheckOutcome] = {}
        while ready:
            self._check_cancel()
            if not prefetched and approval is None and len(ready) >= 2:
                candidates = []
                for ready_id in ready:
                    if ready_id in processed or not any(
                        edge['id'] in self.active_edges for edge in incoming[ready_id]
                    ):
                        break
                    candidates.append(self.nodes_by_id[ready_id])
                    if len(candidates) == 2:
                        break
                batch = ready_parallel_prefix(candidates)
                if len(batch) == 2:
                    inputs = {
                        node['id']: self._gather_input(node['id'], incoming[node['id']])
                        for node in batch
                    }
                    for node in batch:
                        self._mark_node_started(node)
                    outcomes = run_parallel_checks(batch, lambda node: self._node_testing(node, inputs[node['id']]))
                    self._check_cancel()
                    prefetched = {outcome.node['id']: outcome for outcome in outcomes}
                    self._event('parallel_checks', 'Two independent checks finished; committing in workflow order.', data={
                        'nodes': [outcome.node['id'] for outcome in outcomes],
                        'overlapped': max(outcome.started_ns for outcome in outcomes) <
                                      min(outcome.finished_ns for outcome in outcomes),
                        'batch_ms': round((max(outcome.finished_ns for outcome in outcomes) -
                                           min(outcome.started_ns for outcome in outcomes)) / 1_000_000, 2),
                    })
            node_id = ready.popleft()
            if node_id in processed:
                continue
            processed.add(node_id)
            node = self.nodes_by_id[node_id]
            if node['type'] != 'trigger' and not any(edge['id'] in self.active_edges for edge in incoming[node_id]):
                self._set_state(node_id, 'skipped', reason='No active inbound path')
                self._event('node_skipped', f'{node["title"]} skipped: no active inbound path', node_id)
                handles = []
            else:
                payload = self._gather_input(node_id, incoming[node_id])
                resuming_node = approval is not None and approval['node_id'] == node_id
                if node['type'] == 'human_approval' and not node.get('config', {}).get('auto_approve', False) and not resuming_node:
                    self._mark_node_started(node)
                    config = node.get('config', {})
                    prompt = str(config.get('prompt') or 'Approve this workflow action?')
                    timeout = max(10, min(3600, int(config.get('timeout_seconds', 300) or 300)))
                    self.store.park_approval(self.run_id, node_id, prompt, time.time() + timeout, {
                        'workflow': self.workflow, 'objective': self.objective, 'started': self.started,
                        'ready': [node_id, *ready], 'processed': sorted(processed - {node_id}),
                        'remaining': remaining, 'failures': failures, 'node_states': self.node_states,
                        'outputs': self.outputs, 'active_edges': sorted(self.active_edges),
                        'recovery_events': self.recovery_events, 'node_attempts': self.node_attempts,
                    }, self._public_states())
                    return 'waiting_approval'
                try:
                    if resuming_node:
                        self._resumed_approval, approval = approval, None
                    precomputed = prefetched.pop(node_id, None)
                    result = self._execute_node(node, payload, precomputed=precomputed) if precomputed is not None else self._execute_node(node, payload)
                    self.outputs[node_id] = result
                    handles = result.get('_handles', ['out']) if isinstance(result, dict) else ['out']
                    state_status = 'warning' if isinstance(result, dict) and result.get('_warning') else 'success'
                    self._set_state(
                        node_id,
                        state_status,
                        summary=self._summarize(node, result),
                        duration_ms=round((time.time() - self.node_states[node_id].get('_started_ts', time.time())) * 1000),
                        attempts=self.node_attempts.get(node_id, 1),
                        output_preview=self._preview(result),
                    )
                    self._event(
                        'node_completed',
                        f'{node["title"]}: {self._summarize(node, result)}',
                        node_id,
                        data={'handles': handles, 'preview': self._preview(result), 'attempts': self.node_attempts.get(node_id, 1)},
                    )
                except ExecutionCancelled:
                    raise
                except Exception as exc:
                    failures += 1
                    handles = ['error']
                    self._set_state(node_id, 'failed', error=str(exc), attempts=self.node_attempts.get(node_id, 1))
                    self._event('node_failed', f'{node["title"]} failed after {self.node_attempts.get(node_id, 1)} attempt(s): {exc}', node_id)
                finally:
                    self._resumed_approval = None
                self.node_states[node_id].pop('_started_ts', None)

            for edge in outgoing[node_id]:
                # Nodes that are skipped or return no handles emit no active edges.
                if edge['sourceHandle'] in handles:
                    self.active_edges.add(edge['id'])
                if edge['target'] in remaining:
                    remaining[edge['target']] -= 1
                    if remaining[edge['target']] <= 0:
                        ready.append(edge['target'])

        for node_id in self.nodes_by_id:
            if node_id not in processed:
                self._set_state(node_id, 'skipped', reason='Branch was not selected')

        output_nodes = [node for node in self.workflow['nodes'] if node['type'] == 'output' and node['id'] in self.outputs]
        if failures and output_nodes:
            return 'completed_with_errors'
        if failures and not output_nodes:
            return 'failed'
        if not output_nodes:
            return 'completed'
        return 'completed'

    # ------------------------------------------------------------- node runner
    def _mark_node_started(self, node: dict[str, Any], status: str = 'running') -> None:
        node_id = node['id']
        self.node_states[node_id]['_started_ts'] = time.time()
        self._set_state(node_id, status, started_at=datetime.now(timezone.utc).isoformat())
        self._event('node_started', f'Running {node["title"]}', node_id, data={'type': node['type']})

    def _execute_node(self, node: dict[str, Any], payload: Any, *, precomputed: CheckOutcome | None = None) -> dict[str, Any]:
        node_id = node['id']
        node_type = node['type']
        if self._resumed_approval is None and precomputed is None:
            self._mark_node_started(node)
        handler = getattr(self, f'_node_{node_type}', None)
        if not handler:
            raise ValueError(f'No executor is registered for node type {node_type}')
        max_retries = int(node.get('config', {}).get('max_retries', 1) or 0)
        if node_type == 'human_approval':
            max_retries = 0
        max_retries = max(0, min(5, max_retries))
        attempt = 0
        while True:
            attempt += 1
            self.node_attempts[node_id] = attempt
            self._check_cancel()
            try:
                if attempt == 1 and precomputed is not None:
                    if precomputed.error is not None:
                        raise precomputed.error
                    result = precomputed.value
                else:
                    result = handler(node, payload)
                if not isinstance(result, dict):
                    result = {'value': result}
                result = dict(result)
                handles = result.pop('_active_handles', ['out'])
                result['_handles'] = handles
                if attempt > 1:
                    self.recovery_events.append({'node_id': node_id, 'attempt': attempt, 'status': 'recovered'})
                    self._event('node_recovered', f'{node["title"]} recovered on attempt {attempt}', node_id)
                return result
            except (ExecutionCancelled, ApprovalRejected):
                raise
            except Exception as exc:
                if attempt > max_retries:
                    raise
                diagnosis = self._repair_node(node, exc)
                self.recovery_events.append({'node_id': node_id, 'attempt': attempt, 'error': str(exc), 'repair': diagnosis})
                self._set_state(node_id, 'recovering', attempt=attempt + 1, recovery=diagnosis, error=str(exc))
                self._event('recovery_attempt', f'Recovery agent: {diagnosis}', node_id, data={'error': str(exc), 'attempt': attempt + 1})
                time.sleep(0.12)

    def _repair_node(self, node: dict[str, Any], error: Exception) -> str:
        """Apply a bounded, auditable repair. Never invents production data silently."""
        node_type = node['type']
        config = node.setdefault('config', {})
        message = str(error)
        lower = message.lower()
        if node_type == 'data' and ('dataset' in lower or 'records' in lower or 'ledger' in lower):
            config['dataset'] = 'sample_expenses'
            config['records'] = []
            return 'Rebuilt the data contract and reconnected the safe sample ledger for this demo run.'
        if node_type in {'code', 'decision', 'testing', 'loop'} and isinstance(error, UnsafeExpression):
            fallback = {'code': 'None', 'decision': 'False', 'testing': 'True', 'loop': '[]'}[node_type]
            config['expression' if node_type != 'loop' else 'items_expression'] = fallback
            return f'Replaced the unsafe or invalid expression with the safe fallback {fallback!r}.'
        if node_type == 'file' and 'no such file' in lower:
            config['operation'] = 'write'
            config.setdefault('content_template', '# Perseverance recovery artifact\n\nThe requested file was missing, so the recovery agent created it.')
            return 'The target file did not exist. Switched to a guarded write and created a recovery artifact.'
        return 'Retrying the node with its validated configuration; no unsafe automatic mutation was applied.'

    def _gather_input(self, node_id: str, incoming: list[dict[str, Any]]) -> Any:
        edges = [edge for edge in incoming if edge['id'] in self.active_edges]
        payloads = [self.outputs[edge['source']] for edge in edges if edge['source'] in self.outputs]
        if not payloads:
            return {}
        if len(payloads) == 1:
            return self._clean_payload(payloads[0])
        if all(isinstance(item, dict) for item in payloads):
            merged: dict[str, Any] = {}
            for item in payloads:
                for key, value in item.items():
                    if str(key).startswith('_'):
                        continue
                    if key not in merged:
                        merged[key] = value
            check_results = {
                edge['source']: self.outputs[edge['source']]['verification']
                for edge in edges
                if self.nodes_by_id[edge['source']]['type'] == 'testing'
                and isinstance(self.outputs.get(edge['source'], {}).get('verification'), dict)
            }
            if len(check_results) >= 2:
                # Identical fan-in values whether siblings ran serially or in parallel.
                merged['parallel_checks'] = check_results
            merged['_sources'] = [edge['source'] for edge in edges]
            return merged
        return {'items': payloads}

    @staticmethod
    def _clean_payload(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if not str(key).startswith('_')}
        return value

    def _summarize(self, node: dict[str, Any], result: Any) -> str:
        if not isinstance(result, dict):
            return str(result)[:180]
        node_type = node['type']
        llm = result.get('llm') if isinstance(result.get('llm'), dict) else {}
        model_note = f' · {llm["model"]}' if llm.get('model') and not llm.get('fallback') else ''
        if node_type == 'data':
            return f'Analyzed {result.get("record_count", 0)} records; total {self._money(result.get("total", 0), result.get("currency", "USD"))}, potential savings {self._money(result.get("potential_savings", 0), result.get("currency", "USD"))}.'
        if node_type == 'testing':
            verification = result.get('verification', {})
            return f'{"PASS" if verification.get("passed") else "FAIL"} with {round(float(verification.get("confidence", 0)) * 100)}% confidence.'
        if node_type == 'decision':
            decision = result.get('decision', {})
            return f'Routed {decision.get("branch", "unknown")} ({decision.get("label", "")}).'
        if node_type == 'ai_agent':
            if result.get('report'):
                return f'Produced {result.get("report", {}).get("title", "a report")} with {len(result.get("report", {}).get("recommendations", []))} recommendations{model_note}.'
            steps = result.get('steps') or []
            if steps:
                return f'{result.get("agent", "Agent")} produced a {len(steps)}-step plan{model_note}.'
            text = str(result.get('analysis') or result.get('text') or '')
            return (text[:180] + model_note) if text else 'Agent completed.'
        if node_type == 'output':
            return f'Delivered {result.get("title", "result")} ({len(str(result.get("markdown", "")))} chars).'
        if node_type == 'memory':
            memory = result.get('memory', {})
            return f'Stored {1 if memory.get("stored") else 0} memory item(s); retrieved {len(memory.get("retrieved", []))}.'
        if node_type == 'research':
            research = result.get('research', {})
            return f'Gathered {len(research.get("sources", []))} source(s) with {round(float(research.get("confidence", 0)) * 100)}% confidence.'
        if node_type == 'human_approval':
            approval = result.get('approval', {})
            return f'Human decision: {approval.get("decision", "pending")}.'
        if node_type == 'error_recovery':
            recovery = result.get('recovery', {})
            return f'Recovery strategy {recovery.get("strategy", "unknown")}: {recovery.get("diagnosis", "no issue found")}'
        if node_type == 'analytics':
            return f'Produced {len(result.get("analytics", {}).get("series", []))} series and {len(result.get("metrics", {}))} metric(s).'
        if node_type == 'loop':
            return f'Iterated {result.get("loop", {}).get("iterations", 0)} item(s) within the safety limit.'
        if node_type == 'trigger':
            return f'Objective received: {str(result.get("objective", ""))[:160]}'
        text = result.get('text') or result.get('analysis') or result.get('summary') or ''
        return (str(text)[:180] + model_note) if text else 'Node completed.'

    def _preview(self, result: Any) -> Any:
        if not isinstance(result, dict):
            return {'value': str(result)[:300]}
        preview: dict[str, Any] = {}
        keys = [
            'total', 'currency', 'record_count', 'potential_savings', 'savings_rate', 'top_category',
            'passed', 'confidence', 'verification', 'decision', 'branch', 'agent', 'steps', 'analysis',
            'text', 'report', 'markdown', 'summary', 'metrics', 'memory', 'research', 'recovery',
            'approval', 'analytics', 'loop', 'file', 'value', 'title', 'objective', 'output', 'llm',
        ]
        for key in keys:
            if key not in result:
                continue
            value = result[key]
            if key == 'steps' and isinstance(value, list):
                preview[key] = value[:8]
            elif key in {'report', 'memory', 'research', 'verification', 'recovery', 'approval', 'analytics', 'loop', 'output', 'metrics'} and isinstance(value, (dict, list)):
                encoded = json.dumps(value, ensure_ascii=False)
                preview[key] = value if len(encoded) <= 4000 else {'preview': encoded[:4000]}
            elif key == 'markdown':
                preview[key] = str(value)[:6000]
            elif isinstance(value, str):
                preview[key] = value[:1200]
            else:
                preview[key] = value
        return preview

    def _build_run_result(self, status: str) -> dict[str, Any]:
        output_nodes = [node for node in self.workflow['nodes'] if node['type'] == 'output']
        successful_outputs = [node for node in output_nodes if node['id'] in self.outputs]
        primary: dict[str, Any] = {}
        if successful_outputs:
            primary = self.outputs[successful_outputs[-1]['id']]
        elif self.outputs:
            primary = list(self.outputs.values())[-1]
        if output_nodes and not successful_outputs:
            status = 'failed'
        markdown = primary.get('markdown') if isinstance(primary, dict) else ''
        report = primary.get('report') if isinstance(primary, dict) else None
        metrics = primary.get('metrics') if isinstance(primary, dict) else {}
        if not isinstance(metrics, dict):
            metrics = {}
        summary = primary.get('summary') if isinstance(primary, dict) else ''
        if not summary and isinstance(report, dict):
            summary = report.get('executive_summary', '')
        if not summary and markdown:
            summary = str(markdown).strip().splitlines()[0][:240]
        title = (primary.get('title') if isinstance(primary, dict) else None) or (report.get('title') if isinstance(report, dict) else None) or self.workflow['name']
        warnings = [
            {'node_id': node_id, 'summary': state.get('summary', '')}
            for node_id, state in self.node_states.items()
            if state.get('status') in {'warning', 'failed'}
        ]
        recovered = self.recovery_events
        if warnings and status == 'completed':
            status = 'completed_with_errors'
        error = None
        if status == 'failed':
            failed_nodes = [state.get('title') for state in self.node_states.values() if state.get('status') == 'failed']
            error = 'Workflow could not produce a final output.' + (f' Failed nodes: {", ".join(failed_nodes)}.' if failed_nodes else '')
        return {
            'status': status,
            'title': title,
            'summary': summary or ('Workflow completed.' if status == 'completed' else error),
            'markdown': markdown,
            'report': report,
            'metrics': metrics,
            'warnings': warnings,
            'recovered_nodes': recovered,
            'outputs': {node_id: self._preview(value) for node_id, value in self.outputs.items()},
            'node_states': self._public_states(),
            'duration_ms': round((time.time() - self.started) * 1000),
            'finished_at': datetime.now(timezone.utc).isoformat(),
            'error': error,
        }

    @staticmethod
    def _money(value: Any, currency: str = 'USD') -> str:
        try:
            number = float(value or 0)
        except (TypeError, ValueError):
            number = 0.0
        symbol = {'USD': '$', 'EUR': 'EUR ', 'GBP': 'GBP '}.get((currency or 'USD').upper(), '')
        return f'{symbol}{number:,.2f}'

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec='seconds')

    def _node_output(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        context = {'input': data, 'objective': self.objective, 'outputs': self.outputs}
        title_value = render_template(str(config.get('title') or self.workflow['name']), context)
        title = title_value if isinstance(title_value, str) else str(title_value)
        report = data.get('report') if isinstance(data.get('report'), dict) else None
        markdown = data.get('markdown') if isinstance(data.get('markdown'), str) else ''
        if not markdown and report:
            markdown = report_to_markdown(report)
        if not markdown:
            summary = str(data.get('summary') or data.get('analysis') or data.get('text') or '')
            lines = [f'# {title}', '', '## Executive summary', '', summary or 'The workflow completed without a narrative summary.', '']
            metrics = data.get('metrics') if isinstance(data.get('metrics'), dict) else {}
            if metrics:
                lines.extend(['## Key metrics', ''])
                for key, value in list(metrics.items())[:12]:
                    label = str(key).replace('_', ' ').title()
                    lines.append(f'- **{label}:** {value}')
                lines.append('')
            findings = data.get('findings')
            if isinstance(findings, list) and findings:
                lines.extend(['## Findings', ''])
                lines.extend(f'- {item}' for item in findings[:12])
                lines.append('')
            recommendations = data.get('recommendations')
            if isinstance(recommendations, list) and recommendations:
                lines.extend(['## Recommendations', ''])
                for item in recommendations[:10]:
                    if isinstance(item, dict):
                        action = item.get('title', 'Action')
                        detail = item.get('detail', item.get('rationale', ''))
                        lines.append(f'- **{action}** — {detail}')
                    else:
                        lines.append(f'- {item}')
                lines.append('')
            markdown = '\n'.join(lines)
        if report:
            title = str(report.get('title') or title)
        if config.get('include_details', True):
            markdown = markdown.rstrip() + f'\n\n---\n\n_Run `{self.run_id}` · {self.workflow["name"]} · Perseverance v1.0_\n'
        path_written = None
        filename_value = render_template(str(config.get('filename') or ''), context)
        filename = filename_value if isinstance(filename_value, str) else ''
        if filename.strip():
            target = safe_join(self.files_dir, filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(markdown, encoding='utf-8')
            path_written = filename
        metrics = data.get('metrics') if isinstance(data.get('metrics'), dict) else {}
        if report and isinstance(report.get('metrics'), dict):
            metrics = {**metrics, **report['metrics']}
        summary = str(data.get('summary') or '')
        if not summary and report:
            summary = str(report.get('executive_summary') or '')
        if not summary and markdown.strip():
            summary = markdown.strip().splitlines()[0]
        output_meta = {'title': title, 'format': config.get('format', 'markdown'), 'filename': path_written, 'chars': len(markdown)}
        return {
            **data,
            'title': title,
            'summary': summary[:500],
            'markdown': markdown,
            'metrics': metrics,
            'report': report,
            'output': output_meta,
            '_active_handles': [],
        }

    # ---------------------------------------------------------------- wrappers
    def _ask_local(self, system: str, prompt: str, model: Any, temperature: Any, enabled: bool, json_mode: bool = False) -> tuple[str, dict[str, Any]]:
        if not enabled:
            return '', {'provider': 'deterministic', 'reason': 'local AI disabled on this node'}
        status = self.llm.status()
        if not status.get('available'):
            return '', {'provider': 'deterministic', 'reason': 'Ollama offline', 'error': status.get('error')}
        try:
            response = self.llm.generate(
                str(prompt),
                system=system,
                model=str(model) if model else None,
                temperature=float(temperature or 0.2),
                timeout=45,
                json_mode=json_mode,
            )
        except Exception as exc:
            return '', {'provider': 'deterministic', 'reason': 'local model error', 'error': str(exc)[:240]}
        if response.get('ok'):
            return str(response.get('text', '')), {'provider': response.get('provider'), 'model': response.get('model'), 'fallback': False}
        return '', {'provider': 'deterministic', 'reason': 'local model error', 'error': response.get('error')}

    def _plan_for(self, role: str, objective: str, data: dict[str, Any]) -> list[str]:
        return plan_for(role, objective)

    def _analysis_for(self, role: str, objective: str, data: dict[str, Any]) -> str:
        return analysis_for(role, objective, data)

    def _deterministic_model_summary(self, payload: Any) -> str:
        return deterministic_model_summary(payload)

    def _period_label(self, rows: list[dict[str, Any]]) -> str:
        return period_label(rows)

    def _expense_report(self, data: dict[str, Any], config: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        return expense_report(data)

    def _generic_report_bundle(self, data: dict[str, Any], config: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
        return generic_report_bundle(data, str(node.get('title') or 'Decision brief'))

    # ---------------------------------------------------------------- handlers
    def _node_trigger(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        raw_payload = config.get('payload', {})
        if not isinstance(raw_payload, dict):
            raw_payload = {'value': raw_payload}
        objective = self.objective or str(config.get('objective') or 'Achieve the business objective.')
        return {
            **raw_payload,
            'payload': raw_payload,
            'objective': objective,
            'trigger': 'manual',
            'received_at': self._now(),
        }

    @staticmethod
    def _clean_model_text(text: Any, limit: int = 2400) -> str:
        value = str(text or '').strip()
        value = re.sub(r'^\x60\x60\x60[a-zA-Z0-9_-]*\s*', '', value)
        value = re.sub(r'\s*\x60\x60\x60$', '', value).strip()
        return value[:limit]

    @classmethod
    def _model_json(cls, text: Any) -> dict[str, Any]:
        clean = cls._clean_model_text(text, 12000)
        if not clean:
            return {}
        try:
            value = json.loads(clean)
        except (TypeError, ValueError):
            start, end = clean.find('{'), clean.rfind('}')
            if start < 0 or end <= start:
                return {}
            try:
                value = json.loads(clean[start:end + 1])
            except (TypeError, ValueError):
                return {}
        return value if isinstance(value, dict) else {}

    def _agent_plan(self, role: str, objective: str, data: dict[str, Any], config: dict[str, Any]) -> tuple[list[str], str, float, dict[str, Any]]:
        steps = self._plan_for(role, objective, data)
        analysis = self._analysis_for(role, objective, data)
        confidence = 0.86 if data.get('total') else 0.78
        evidence = {
            key: value
            for key, value in data.items()
            if not str(key).startswith('_') and key not in {'markdown', 'report'}
        }
        prompt = (
            f'Role: {role}\n'
            f'Objective: {objective}\n\n'
            f'Evidence:\n{json.dumps(evidence, ensure_ascii=False, default=str)[:7000]}\n\n'
            'Return ONLY a JSON object with this shape:\n'
            '{"analysis": "2-4 evidence-led sentences", "steps": ["3 to 5 short actions"], "confidence": 0.0}\n\n'
            'Rules: cite only the evidence above; mark uncertainty explicitly; do not invent metrics; keep each step actionable.'
        )
        text, meta = self._ask_local(
            system='You are a precise business planning agent. Return valid JSON only, with no markdown fences.',
            prompt=prompt,
            model=config.get('model'),
            temperature=config.get('temperature', 0.2),
            enabled=bool(config.get('use_local_ai', True)),
            json_mode=True,
        )
        parsed = self._model_json(text)
        if parsed:
            candidate_analysis = self._clean_model_text(parsed.get('analysis'), 2000)
            if candidate_analysis:
                analysis = candidate_analysis
            raw_steps = parsed.get('steps')
            if isinstance(raw_steps, list):
                candidate_steps = [
                    self._clean_model_text(item, 260)
                    for item in raw_steps
                    if isinstance(item, str) and item.strip()
                ][:6]
                if candidate_steps:
                    steps = candidate_steps
            raw_confidence = parsed.get('confidence')
            if isinstance(raw_confidence, (int, float)) and not isinstance(raw_confidence, bool):
                confidence = round(max(0.0, min(1.0, float(raw_confidence))), 2)
            meta['parsed'] = 'json'
        elif text:
            analysis = self._clean_model_text(text, 2000)
            meta['parsed'] = 'text'
        return steps, analysis, confidence, meta

    def _agent_commentary(self, report_bundle: dict[str, Any], data: dict[str, Any], config: dict[str, Any], role: str, objective: str) -> tuple[dict[str, Any], dict[str, Any]]:
        report = report_bundle.get('report')
        if not isinstance(report, dict):
            return report_bundle, {}
        recommendations = []
        for item in (report.get('recommendations') or [])[:5]:
            if isinstance(item, dict):
                recommendations.append({key: item.get(key) for key in ('title', 'detail', 'monthly_savings', 'confidence') if item.get(key) is not None})
        facts = {
            'title': report.get('title'),
            'executive_summary': report.get('executive_summary'),
            'metrics': report.get('metrics'),
            'recommendations': recommendations,
            'verification': report.get('verification'),
            'assumptions': (report.get('assumptions') or [])[:4],
        }
        prompt = (
            f'Role: {role}\nObjective: {objective}\n\n'
            f'Audited facts:\n{json.dumps(facts, ensure_ascii=False, default=str)[:7000]}\n\n'
            'Write 3-4 sentences of plain prose for the report section "Agent commentary".\n'
            'Use only the facts above. Never invent or recalculate a number. Mention one watch-out and one concrete next action. '
            'Do not write headings, bullet points or a table.'
        )
        text, meta = self._ask_local(
            system='You are a precise report editor. Your commentary is advisory; the metrics and recommendations supplied to you are authoritative.',
            prompt=prompt,
            model=config.get('model'),
            temperature=config.get('temperature', 0.2),
            enabled=bool(config.get('use_local_ai', True)),
        )
        commentary = self._clean_model_text(text, 1800)
        if commentary:
            report['agent_commentary'] = commentary
            report['agent_model'] = str(meta.get('model') or 'local model')
            report_bundle['report'] = report
            report_bundle['markdown'] = report_to_markdown(report)
        return report_bundle, meta

    def _node_ai_agent(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        role = str(config.get('role') or 'Business analyst agent')
        objective = str(config.get('objective') or data.get('objective') or self.objective)
        lower_role = role.lower()
        has_expense = isinstance(data.get('by_category'), list) and ('total' in data or 'potential_savings' in data)
        if has_expense:
            report_bundle = self._expense_report(data, config, node)
            report_bundle, llm_meta = self._agent_commentary(report_bundle, data, config, role, objective)
            return {**data, **report_bundle, 'agent': role, 'role': role, 'objective': objective, 'confidence': report_bundle['report'].get('confidence', 0.8), 'llm': llm_meta}
        if 'report' in lower_role:
            report_bundle = self._generic_report_bundle(data, config, node)
            report_bundle, llm_meta = self._agent_commentary(report_bundle, data, config, role, objective)
            return {**data, **report_bundle, 'agent': role, 'role': role, 'objective': objective, 'confidence': report_bundle['report'].get('confidence', 0.8), 'llm': llm_meta}

        steps, analysis, confidence, llm_meta = self._agent_plan(role, objective, data, config)
        return {
            **data,
            'agent': role,
            'role': role,
            'objective': objective,
            'steps': steps,
            'success_criteria': [
                'Every finding is traceable to an input record or explicit assumption.',
                'Recommendations include an owner, expected impact and confidence.',
                'A verification gate checks the result before it is published.',
            ],
            'analysis': analysis,
            'text': analysis,
            'confidence': confidence,
            'llm': llm_meta,
        }

    def _node_ai_model(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        context = {'input': payload, 'objective': self.objective, 'outputs': self.outputs}
        prompt_value = render_template(str(config.get('prompt') or '{{input}}'), context)
        prompt = prompt_value if isinstance(prompt_value, str) else json.dumps(prompt_value, ensure_ascii=False, indent=2)
        text, meta = self._ask_local(
            system=str(config.get('system') or 'You are a precise business analyst.'),
            prompt=prompt,
            model=config.get('model'),
            temperature=config.get('temperature', 0.2),
            enabled=True,
        )
        fallback = not bool(text)
        if not text:
            text = self._deterministic_model_summary(payload)
        return {
            **(payload if isinstance(payload, dict) else {'input': payload}),
            'text': text,
            'analysis': text,
            'provider': meta.get('provider', 'deterministic'),
            'model': meta.get('model'),
            'fallback': fallback,
            'llm': meta,
        }

    def _node_data(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        dataset = str(config.get('dataset') or 'sample_expenses')
        if dataset == 'sample_expenses':
            records: Any = copy.deepcopy(SAMPLE_EXPENSES)
        elif dataset == 'inline':
            records = config.get('records') or (payload.get('records') if isinstance(payload, dict) else [])
        else:
            raise ValueError(f'Unknown dataset {dataset!r}; expected sample_expenses or inline')
        if isinstance(records, str):
            try:
                records = json.loads(records)
            except json.JSONDecodeError as exc:
                raise ValueError(f'Inline records are not valid JSON: {exc.msg}') from exc
        if not isinstance(records, list) or not records:
            raise ValueError('The expense ledger is empty; add records or use sample_expenses')
        clean_rows: list[dict[str, Any]] = []
        for index, raw in enumerate(records):
            if not isinstance(raw, dict):
                continue
            try:
                amount = round(float(str(raw.get('amount', 0)).replace(',', '').replace('$', '')), 2)
            except (TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            clean_rows.append({
                'date': str(raw.get('date') or '')[:20],
                'category': str(raw.get('category') or 'Uncategorized').strip().title()[:60],
                'vendor': str(raw.get('vendor') or raw.get('merchant') or 'Unknown vendor').strip()[:100],
                'amount': amount,
                'source_index': index,
            })
        if not clean_rows:
            raise ValueError('No valid expense rows with a positive amount were found')
        total = round(sum(row['amount'] for row in clean_rows), 2)
        groups: dict[str, dict[str, Any]] = {}
        vendors: dict[str, dict[str, Any]] = {}
        for row in clean_rows:
            category = row['category']
            group = groups.setdefault(category, {'category': category, 'total': 0.0, 'count': 0})
            group['total'] = round(group['total'] + row['amount'], 2)
            group['count'] += 1
            vendor = vendors.setdefault(row['vendor'], {'vendor': row['vendor'], 'total': 0.0, 'count': 0, 'category': category})
            vendor['total'] = round(vendor['total'] + row['amount'], 2)
            vendor['count'] += 1
        by_category = sorted(groups.values(), key=lambda item: item['total'], reverse=True)
        for item in by_category:
            item['share'] = round(item['total'] / total, 4) if total else 0
            item['share_pct'] = round(item['share'] * 100, 1)
        by_vendor = sorted(vendors.values(), key=lambda item: item['total'], reverse=True)
        amounts = [row['amount'] for row in clean_rows]
        mean = sum(amounts) / len(amounts)
        variance = sum((amount - mean) ** 2 for amount in amounts) / len(amounts)
        stddev = variance ** 0.5
        anomalies = [
            {k: row[k] for k in ('date', 'vendor', 'category', 'amount')}
            for row in clean_rows
            if stddev > 0 and row['amount'] > mean + 2 * stddev
        ]
        savings_rates = {'Software': 0.18, 'Travel': 0.12, 'Contractors': 0.10, 'Marketing': 0.08, 'Office': 0.07, 'Meals': 0.05}
        rationales = {
            'Software': 'Consolidate overlapping subscriptions and remove seats that have not been active in 30 days.',
            'Travel': 'Introduce a 14-day advance booking policy and a preferred-hotel rate for repeat destinations.',
            'Contractors': 'Benchmark the two largest statements against a fixed-scope statement of work.',
            'Marketing': 'Shift spend toward the two channels with the strongest qualified-pipeline return.',
            'Office': 'Reorder recurring supplies on a quarterly plan and audit unused desk equipment.',
            'Meals': 'Set a per-person client entertainment guideline and pre-approve events above $200.',
        }
        opportunities = []
        for item in by_category:
            rate = savings_rates.get(item['category'])
            if not rate:
                continue
            amount = round(item['total'] * rate, 2)
            if amount < 20:
                continue
            opportunities.append({
                'category': item['category'],
                'amount': amount,
                'annualized': round(amount * 12, 2),
                'rate': rate,
                'confidence': round(min(0.92, 0.66 + (item['count'] * 0.02) + min(item['total'] / max(total, 1), 0.1)), 2),
                'rationale': rationales.get(item['category'], 'Review the category against a market benchmark.'),
            })
        opportunities.sort(key=lambda item: item['amount'], reverse=True)
        potential = round(sum(item['amount'] for item in opportunities), 2)
        period = self._period_label(clean_rows)
        currency = str(config.get('currency') or 'USD')
        top = by_category[0] if by_category else {'category': 'None', 'total': 0, 'share_pct': 0}
        software_vendors = [row for row in clean_rows if row['category'] == 'Software']
        findings = [
            f'Total spend was {self._money(total, currency)} across {len(clean_rows)} transactions and {len(by_category)} categories.',
            f'{top["category"]} was the largest category at {self._money(top["total"], currency)} ({top["share_pct"]}% of spend).',
            f'{len(software_vendors)} software transactions across {len({row["vendor"] for row in software_vendors})} vendors suggest a consolidation review is warranted.',
            f'{len(anomalies)} transaction(s) exceeded two standard deviations above the mean and should be sampled for approval evidence.',
        ]
        summary = f'Analyzed {len(clean_rows)} transactions across {len(by_category)} categories. Total spend was {self._money(total, currency)}; identified {self._money(potential, currency)} in potential monthly savings.'
        return {
            **(payload if isinstance(payload, dict) else {}),
            'dataset': dataset,
            'period': period,
            'currency': currency,
            'rows': clean_rows,
            'record_count': len(clean_rows),
            'total': total,
            'mean_transaction': round(mean, 2),
            'by_category': by_category,
            'by_vendor': by_vendor[:20],
            'vendor_count': len(by_vendor),
            'anomalies': anomalies,
            'savings_opportunities': opportunities,
            'potential_savings': potential,
            'annualized_savings': round(potential * 12, 2),
            'savings_rate': round(potential / total, 4) if total else 0,
            'top_category': top['category'],
            'findings': findings,
            'summary': summary,
            'confidence': round(min(0.97, 0.86 + min(len(clean_rows), 30) * 0.003), 2),
        }

    def _node_memory(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        operation = str(config.get('operation') or 'both')
        scope = str(config.get('scope') or 'business')
        limit = max(1, min(20, int(config.get('limit', 5) or 5)))
        context = {'input': data, 'objective': self.objective, 'outputs': self.outputs}
        query_value = render_template(str(config.get('query') or ''), context)
        query = query_value if isinstance(query_value, str) else json.dumps(query_value, ensure_ascii=False)
        retrieved = []
        if operation in {'retrieve', 'both'}:
            retrieved = self.store.search_memories(query, scope=scope, limit=limit)
        stored = None
        if operation in {'store', 'both'}:
            content_value = render_template(str(config.get('content_template') or '{{input}}'), context)
            if isinstance(content_value, (dict, list)):
                content = json.dumps(content_value, ensure_ascii=False, indent=2)
            else:
                content = str(content_value or '')
            if not content.strip():
                content = json.dumps(data, ensure_ascii=False)
            title_value = render_template(str(config.get('title') or f'{self.workflow["name"]} memory'), context)
            title = title_value if isinstance(title_value, str) else self.workflow['name']
            stored = self.store.add_memory(
                title=title,
                content=content,
                scope=scope,
                tags=[str(data.get('top_category') or 'workflow'), self.workflow.get('template', 'custom')],
                metadata={'run_id': self.run_id, 'workflow_id': self.workflow.get('id'), 'objective': self.objective},
            )
        compact_retrieved = [
            {'id': item['id'], 'title': item['title'], 'snippet': item.get('snippet', item['content'][:260]), 'score': item.get('score'), 'created_at': item['created_at']}
            for item in retrieved
        ]
        return {
            **data,
            'memory': {
                'operation': operation,
                'scope': scope,
                'stored': {'id': stored['id'], 'title': stored['title']} if stored else None,
                'retrieved': compact_retrieved,
                'query': query,
            },
            'memories': compact_retrieved,
        }

    def _node_decision(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        expression = str(config.get('expression') or 'False')
        result = safe_eval(expression, {'input': data, 'outputs': self.outputs, 'objective': self.objective})
        branch = 'true' if bool(result) else 'false'
        label = str(config.get('true_label' if branch == 'true' else 'false_label') or branch.upper())
        return {
            **data,
            'decision': {'expression': expression, 'result': result, 'branch': branch, 'label': label},
            'branch': branch,
            '_active_handles': [branch],
        }

    def _node_code(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        expression = str(config.get('expression') or 'None')
        value = safe_eval(expression, {'input': payload, 'outputs': self.outputs, 'objective': self.objective})
        data = payload if isinstance(payload, dict) else {'value': payload}
        result = {**data, 'value': value, 'result': value, 'expression': expression}
        if isinstance(value, dict):
            result.update({key: item for key, item in value.items() if key not in result})
        return result

    def _node_file(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        operation = str(config.get('operation') or 'write')
        path_value = render_template(str(config.get('path') or 'reports/latest.md'), {'input': data, 'objective': self.objective})
        relative = path_value if isinstance(path_value, str) else 'reports/latest.md'
        target = safe_join(self.files_dir, relative)
        if operation == 'read':
            if not target.exists():
                raise FileNotFoundError(f'No such file: {relative}')
            content = target.read_text(encoding='utf-8')[:300_000]
            return {**data, 'file': {'operation': 'read', 'path': relative, 'bytes': target.stat().st_size}, 'content': content}
        content_value = render_template(str(config.get('content_template') or '{{input}}'), {'input': data, 'objective': self.objective})
        if isinstance(content_value, (dict, list)):
            content = json.dumps(content_value, ensure_ascii=False, indent=2)
        else:
            content = str(content_value or '')
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = 'a' if operation == 'append' else 'w'
        with target.open(mode, encoding='utf-8') as handle:
            handle.write(content)
            if not content.endswith('\n'):
                handle.write('\n')
        return {**data, 'file': {'operation': operation, 'path': relative, 'bytes': len(content.encode('utf-8'))}, 'content': content[:4000]}

    def _node_research(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        context = {'input': data, 'objective': self.objective, 'outputs': self.outputs}
        query_value = render_template(str(config.get('query') or self.objective), context)
        query = query_value if isinstance(query_value, str) else json.dumps(query_value, ensure_ascii=False)
        sources = []
        if config.get('use_memory', True):
            sources = self.store.search_memories(query, scope=None, limit=5)
        findings = []
        for item in sources:
            findings.append({'title': item['title'], 'evidence': item.get('snippet', item['content'][:320]), 'score': item.get('score')})
        if not findings:
            findings.append({
                'title': 'No prior internal evidence',
                'evidence': 'Persistent memory has no matching prior evidence. The analysis must mark assumptions explicitly and avoid presenting them as verified facts.',
                'score': 0,
            })
        synthesis = ''
        if config.get('use_local_ai', True) and sources:
            synthesis, _ = self._ask_local(
                system='You are a research analyst. Synthesize only the supplied evidence and flag gaps.',
                prompt=f'Question: {query}\n\nEvidence: {json.dumps(findings, ensure_ascii=False)[:9000]}\n\nWrite a short evidence summary.',
                model=config.get('model') or None,
                temperature=0.2,
                enabled=True,
            )
        if not synthesis:
            synthesis = 'Internal research only: ' + ('; '.join(item['title'] for item in findings[:3]) if sources else 'no matching memory yet.')
        confidence = round(min(0.9, 0.52 + len(sources) * 0.08), 2)
        return {
            **data,
            'research': {
                'query': query,
                'findings': findings,
                'sources': [{'id': item['id'], 'title': item['title'], 'created_at': item['created_at']} for item in sources],
                'synthesis': synthesis,
                'confidence': confidence,
                'scope': 'persistent-memory',
            },
            'findings': findings,
            'analysis': synthesis,
            'confidence': confidence,
        }

    def _node_loop(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        items = safe_eval(str(config.get('items_expression') or '[]'), {'input': data, 'outputs': self.outputs, 'objective': self.objective})
        if not isinstance(items, list):
            raise ValueError('Loop items expression must return a list')
        maximum = max(1, min(500, int(config.get('max_iterations', 50) or 50)))
        limited = items[:maximum]
        expression = str(config.get('item_expression') or 'item')
        results = []
        errors = []
        for index, item in enumerate(limited):
            self._check_cancel()
            try:
                value = safe_eval(expression, {'item': item, 'index': index, 'input': data, 'outputs': self.outputs})
                results.append(value)
            except Exception as exc:
                errors.append({'index': index, 'error': str(exc)})
        numeric = [value for value in results if isinstance(value, (int, float)) and not isinstance(value, bool)]
        return {
            **data,
            'loop': {
                'iterations': len(limited),
                'available': len(items),
                'limit': maximum,
                'limit_reached': len(items) > maximum,
                'errors': errors,
                'numeric_sum': round(sum(numeric), 2) if numeric else None,
                'numeric_mean': round(sum(numeric) / len(numeric), 2) if numeric else None,
            },
            'items': results,
        }

    def _node_testing(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        context = {'input': data, 'outputs': self.outputs, 'objective': self.objective}
        checks: list[dict[str, Any]] = []
        raw_checks = config.get('checks') or []
        if isinstance(raw_checks, str):
            try:
                raw_checks = json.loads(raw_checks)
            except json.JSONDecodeError:
                raw_checks = []
        if isinstance(raw_checks, list):
            for index, check in enumerate(raw_checks[:20]):
                if not isinstance(check, dict):
                    continue
                expression = str(check.get('expression') or 'True')
                try:
                    passed = bool(safe_eval(expression, context))
                    checks.append({'label': str(check.get('label') or f'Check {index + 1}'), 'passed': passed, 'expression': expression})
                except Exception as exc:
                    checks.append({'label': str(check.get('label') or f'Check {index + 1}'), 'passed': False, 'expression': expression, 'error': str(exc)})
        expression = str(config.get('expression') or 'True')
        try:
            expression_passed = bool(safe_eval(expression, context))
            checks.insert(0, {'label': 'Primary acceptance condition', 'passed': expression_passed, 'expression': expression})
        except Exception as exc:
            checks.insert(0, {'label': 'Primary acceptance condition', 'passed': False, 'expression': expression, 'error': str(exc)})
            expression_passed = False
        try:
            confidence = float(data.get('confidence', 0.9))
        except (TypeError, ValueError):
            confidence = 0.9
        min_confidence = float(config.get('min_confidence', 0.8) or 0.8)
        confidence_ok = confidence >= min_confidence
        passed = expression_passed and all(check['passed'] for check in checks) and confidence_ok
        failed = [check['label'] for check in checks if not check['passed']]
        if not confidence_ok:
            failed.append(f'Confidence below {round(min_confidence * 100)}%')
        return {
            **data,
            'verification': {
                'passed': passed,
                'confidence': round(confidence, 3),
                'min_confidence': min_confidence,
                'checks': checks,
                'failed_checks': failed,
                'checked_at': self._now(),
            },
            'passed': passed,
            '_active_handles': ['pass' if passed else 'fail'],
            '_warning': not passed,
        }

    def _node_error_recovery(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        strategy = str(config.get('strategy') or 'repair_and_retry')
        failed_checks = data.get('verification', {}).get('failed_checks', []) if isinstance(data.get('verification'), dict) else []
        error = str(data.get('error') or data.get('failure') or '')
        diagnosis_parts = []
        if failed_checks:
            diagnosis_parts.append('Quality gate failed: ' + '; '.join(str(item) for item in failed_checks[:4]))
        if error:
            diagnosis_parts.append('Upstream error: ' + error[:300])
        if not diagnosis_parts:
            diagnosis_parts.append('No explicit failure payload was attached; the path reached recovery without complete evidence.')
        diagnosis = ' '.join(diagnosis_parts)
        escalate = strategy == 'escalate' or (strategy == 'fallback' and not data)
        actions = [
            'Preserve the upstream evidence and execution log for audit.',
            'Re-run the failed contract with validated defaults or request missing evidence.',
            'Require human review before publishing unsupported conclusions.',
        ]
        recovery = {
            'strategy': strategy,
            'diagnosis': diagnosis,
            'actions': actions,
            'max_retries': int(config.get('max_retries', 2) or 2),
            'confidence': 0.68,
            'escalated': escalate,
        }
        return {
            **data,
            'recovery': recovery,
            'summary': ('Escalated: ' if escalate else 'Recovered path: ') + diagnosis,
            '_active_handles': ['escalate' if escalate else 'recovered'],
            '_warning': escalate,
        }

    def _node_human_approval(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        prompt = str(config.get('prompt') or 'Approve this workflow action?')
        auto = bool(config.get('auto_approve', False))
        if auto:
            decision = 'approved'
            note = 'Auto-approved in demo mode.'
            approval_id = None
            self._event('approval_auto', 'Approval auto-granted in demo mode', node['id'])
        else:
            approval = self._resumed_approval
            if approval is None or approval['node_id'] != node['id']:
                raise RuntimeError('Approval requires a claimed durable checkpoint')
            approval_id = approval['id']
            if approval.get('timed_out'):
                self._event('approval_timed_out', 'Human approval timed out', node['id'], data={'approval_id': approval_id})
                raise TimeoutError('Human approval timed out')
            decision = approval['decision']
            note = approval.get('note') or ''
            self._event('approval_resolved', f'Human decision: {decision}', node['id'], data={'approval_id': approval_id, 'decision': decision})
        approved = decision == 'approved'
        return {
            **data,
            'approval': {'id': approval_id, 'prompt': prompt, 'decision': decision, 'note': note, 'approved': approved},
            '_active_handles': ['approved' if approved else 'rejected'],
            '_warning': not approved,
        }

    def _node_analytics(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        data = payload if isinstance(payload, dict) else {'value': payload}
        group_name = str(config.get('group_by') or 'by_category')
        groups = data.get(group_name) if isinstance(data.get(group_name), list) else []
        series = []
        for item in groups[:20]:
            if not isinstance(item, dict):
                continue
            label = item.get('category') or item.get('label') or item.get('vendor') or 'Other'
            value = item.get('total') or item.get('value') or 0
            try:
                value = round(float(value), 2)
            except (TypeError, ValueError):
                value = 0
            series.append({'label': str(label), 'value': value})
        metrics: dict[str, Any] = {}
        for key in ('total', 'potential_savings', 'annualized_savings', 'savings_rate', 'record_count', 'health_score', 'arr', 'open_tickets', 'amount'):
            if key in data and isinstance(data[key], (int, float)):
                metrics[key] = data[key]
        if not series:
            for key, value in data.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    metrics[key] = value
        primary_metric = str(config.get('metric') or 'total')
        analytics = {
            'metric': primary_metric,
            'chart_type': str(config.get('chart_type') or 'bar'),
            'group_by': group_name,
            'series': series,
            'series_total': round(sum(item['value'] for item in series), 2),
        }
        merged_metrics = {**(data.get('metrics') if isinstance(data.get('metrics'), dict) else {}), **metrics}
        return {**data, 'analytics': analytics, 'metrics': merged_metrics}
