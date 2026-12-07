"""Deterministic workflow evaluations with immutable snapshots and no live effects."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Any
from uuid import uuid4

from .engine import WorkflowEngine
from .security import validate_workflow
from .store import Store, utc_now

TERMINAL = {'completed', 'completed_with_errors', 'failed', 'cancelled'}
HISTORY_LIMIT = 30
FIXTURE_LIMIT = 100
ASSERTION_LIMIT = 32


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _text(value: Any, label: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise ValueError(f'{label} must be a {"possibly empty" if empty else "nonempty"} string up to {limit} characters')
    return value.strip()


def _scalar(value: Any) -> bool:
    return (
        value is None or isinstance(value, bool)
        or (isinstance(value, str) and len(value) <= 256)
        or (isinstance(value, int) and value.bit_length() <= 256)
        or (isinstance(value, float) and math.isfinite(value))
    )


def _bounded_dict(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or len(value) > ASSERTION_LIMIT:
        raise ValueError(f'{label} must be an object with at most {ASSERTION_LIMIT} entries')
    return {_text(key, label + ' key', 80): val for key, val in value.items()}


def _assertions(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.keys() - {'status', 'metrics', 'nodes'}:
        raise ValueError('Expected assertions must contain status, metrics, or nodes')
    metrics = _bounded_dict(raw.get('metrics', {}), 'Metrics')
    if not all(_scalar(value) for value in metrics.values()):
        raise ValueError('Expected metric values must be short JSON scalars')
    nodes = {key: _text(value, 'Expected node status', 32)
             for key, value in _bounded_dict(raw.get('nodes', {}), 'Nodes').items()}
    expected = {'metrics': metrics, 'nodes': nodes}
    if 'status' in raw:
        status = _text(raw['status'], 'Expected status', 32)
        if status not in TERMINAL:
            raise ValueError('Expected status must be a terminal run status')
        expected['status'] = status
    return expected


def _snapshot(workflow: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
    try:
        encoded = _json(workflow)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError('Workflow snapshot must be finite JSON') from exc
    if len(encoded) > 512_000:
        raise ValueError('Workflow snapshot exceeds 512,000 bytes')
    graph = validate_workflow(json.loads(encoded), require_trigger=True)
    return graph, encoded, hashlib.sha256(encoded.encode('ascii')).hexdigest()


def _metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    eligible = {k: v for k, v in raw.items() if isinstance(k, str) and 0 < len(k) <= 80 and _scalar(v)}
    return dict(sorted(eligible.items())[:ASSERTION_LIMIT])


def _states(raw: Any) -> dict[str, str]:
    return {
        k: v['status'] for k, v in (raw or {}).items()
        if isinstance(v, dict) and isinstance(v.get('status'), str)
    }


class _OfflineModel:
    def status(self) -> dict[str, Any]:
        return {'available': False, 'error': 'Replay runs offline'}

    def generate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError('Model calls are disabled in replay')


class _ReplayEngine(WorkflowEngine):
    def __init__(self, store: Store, root: Path, approvals: dict[str, str]) -> None:
        super().__init__(store, _OfflineModel(), root)
        self.simulated_approvals = approvals

    def _node_human_approval(self, node: dict[str, Any], payload: Any) -> dict[str, Any]:
        config = node.get('config', {})
        default = 'approved' if config.get('auto_approve') is True else 'rejected'
        decision = self.simulated_approvals.get(node['id'], default)
        approved = decision == 'approved'
        data = payload if isinstance(payload, dict) else {'value': payload}
        return {
            **data,
            'approval': {
                'id': None, 'decision': decision, 'approved': approved,
                'prompt': str(config.get('prompt') or 'Approve this workflow action?'),
                'note': 'Simulated in offline replay.',
            },
            '_active_handles': [decision],
            '_warning': not approved,
        }


class ReplayService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self._workers = BoundedSemaphore(2)
        with store.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS replay_fixtures (
                    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, workflow TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_replay_fixtures ON replay_fixtures(workflow_id);
                CREATE TABLE IF NOT EXISTS replay_evaluations (
                    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, data TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_replay_evaluations ON replay_evaluations(workflow_id);
            """)

    def list_fixtures(self, workflow_id: str) -> list[dict[str, Any]]:
        return self._list('replay_fixtures', workflow_id, FIXTURE_LIMIT)

    def list_evaluations(self, workflow_id: str) -> list[dict[str, Any]]:
        return self._list('replay_evaluations', workflow_id, HISTORY_LIMIT)

    def _list(self, table: str, workflow_id: str, limit: int) -> list[dict[str, Any]]:
        with self.store.connect() as connection:
            rows = connection.execute(
                f'SELECT data FROM {table} WHERE workflow_id = ? ORDER BY rowid DESC LIMIT ?',
                (workflow_id, limit),
            ).fetchall()
        return [json.loads(row['data']) for row in rows]

    def save_fixture(self, workflow_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError('Fixture must be an object')
        workflow = self.store.get_workflow(workflow_id)
        if workflow is None:
            raise KeyError('Workflow not found')
        name = _text(body.get('name'), 'Fixture name', 120)
        objective = _text(body.get('objective', ''), 'Objective', 1000, empty=True)
        expected = _assertions(body.get('expected', {}))
        choices = _bounded_dict(body.get('approvals', {}), 'Approvals')
        graph, encoded, digest = _snapshot(workflow)
        if expected['nodes'].keys() - {node['id'] for node in graph['nodes']}:
            raise ValueError('Expected node IDs must exist in the saved workflow')
        if choices.keys() - {node['id'] for node in graph['nodes'] if node['type'] == 'human_approval'}:
            raise ValueError('Approval choices must name existing approval nodes')
        if any(decision not in ('approved', 'rejected') for decision in choices.values()):
            raise ValueError('Simulated approvals must be approved or rejected')
        fixture = {
            'id': f'fixture-{uuid4().hex}', 'workflow_id': workflow_id, 'name': name, 'objective': objective,
            'expected': expected, 'approvals': choices, 'workflow_hash': digest, 'created_at': utc_now(),
        }
        with self.store.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            count = connection.execute('SELECT COUNT(*) FROM replay_fixtures WHERE workflow_id = ?', (workflow_id,)).fetchone()[0]
            if count >= FIXTURE_LIMIT:
                raise ValueError(f'A workflow can have at most {FIXTURE_LIMIT} fixtures')
            connection.execute('INSERT INTO replay_fixtures VALUES (?, ?, ?, ?)',
                               (fixture['id'], workflow_id, encoded, _json(fixture)))
            connection.commit()
        return fixture

    def run_fixture(self, fixture_id: str) -> dict[str, Any]:
        with self.store.connect() as connection:
            row = connection.execute('SELECT workflow, data FROM replay_fixtures WHERE id = ?', (fixture_id,)).fetchone()
        if row is None:
            raise KeyError('Fixture not found')
        fixture = json.loads(row['data'])
        graph, _, digest = _snapshot(json.loads(row['workflow']))
        return self._evaluate(graph, fixture['workflow_id'], digest, fixture['objective'],
                              fixture['expected'], fixture['approvals'], fixture_id=fixture_id)

    def replay_run(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_run(run_id, include_events=False)
        if run is None:
            raise KeyError('Run not found')
        if run['status'] not in TERMINAL:
            raise ValueError('Wait until the original run finishes before replaying it')
        snap = self.store.get_run_snapshot(run_id)
        if not snap:
            raise KeyError('This run has no pinned workflow snapshot to replay')
        graph, _, digest = _snapshot(snap['workflow'])
        choices = {item['node_id']: item['decision'] for item in reversed(run.get('approvals', []))
                   if item.get('node_id') and item.get('decision') in ('approved', 'rejected')}
        expected = {'status': run['status'], 'metrics': _metrics((run.get('result') or {}).get('metrics')),
                    'nodes': _states(run.get('node_states'))}
        return self._evaluate(graph, run['workflow_id'], digest, snap.get('objective') or '',
                              expected, choices, source_run_id=run_id)

    def _evaluate(self, graph: dict[str, Any], workflow_id: str, digest: str, objective: str,
                  expected: dict[str, Any], approvals: dict[str, str], *,
                  fixture_id: str | None = None, source_run_id: str | None = None) -> dict[str, Any]:
        # The main engine pauses before dispatching human approval nodes. Force
        # demo mode only on this private copy; the override still uses simulated
        # choices and defaults to rejecting nodes not originally auto-approved.
        executable = json.loads(_json(graph))
        private_choices = dict(approvals)
        for node in executable['nodes']:
            if node['type'] == 'human_approval':
                config = node['config']
                private_choices.setdefault(node['id'], 'approved' if config.get('auto_approve') is True else 'rejected')
                config['auto_approve'] = True
        if not self._workers.acquire(blocking=False):
            raise ValueError('Two offline evaluations are already running; try again shortly')
        try:
            with TemporaryDirectory(prefix='perseverance-replay-') as directory:
                root = Path(directory)
                ephemeral = Store(root / 'replay.sqlite3')
                run = ephemeral.create_run(workflow_id, graph['name'], objective, trigger='replay')
                result = _ReplayEngine(ephemeral, root, private_choices).execute(run['id'], executable, objective)
                record = ephemeral.get_run(run['id'], include_events=False)
        finally:
            self._workers.release()
        status = result.get('status', 'failed')
        metrics = _metrics(result.get('metrics'))
        states = _states(record.get('node_states') if record else {})
        diffs = []

        def check(field, key, target, values):
            actual = values.get(key)
            if key not in values or actual != target or isinstance(actual, bool) != isinstance(target, bool):
                diff = {'field': field, 'expected': target, 'actual': actual}
                if key not in values:
                    diff['missing'] = True
                diffs.append(diff)

        check('status', 'status', expected.get('status', 'completed'), {'status': status})
        for kind, observed in (('metrics', metrics), ('nodes', states)):
            for key, value in sorted(expected.get(kind, {}).items()):
                check(f'{kind}.{key}', key, value, observed)
        evaluation = {
            'id': f'evaluation-{uuid4().hex}', 'workflow_id': workflow_id, 'fixture_id': fixture_id,
            'source_run_id': source_run_id, 'workflow_hash': digest, 'passed': not diffs, 'diffs': diffs,
            'status': status, 'metrics': metrics, 'node_states': states, 'mode': 'offline', 'created_at': utc_now(),
        }
        with self.store.connect() as connection:
            connection.execute('INSERT INTO replay_evaluations VALUES (?, ?, ?)', (evaluation['id'], workflow_id, _json(evaluation)))
            connection.execute("""
                DELETE FROM replay_evaluations WHERE workflow_id = ? AND rowid NOT IN (
                    SELECT rowid FROM replay_evaluations WHERE workflow_id = ? ORDER BY rowid DESC LIMIT ?
                )""", (workflow_id, workflow_id, HISTORY_LIMIT))
            connection.commit()
        return evaluation
