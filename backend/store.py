"""SQLite persistence for workflows, runs, events, memory and approvals."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .security import validate_workflow
from .templates import blank_workflow, customer_workflow, expense_workflow, invoice_workflow


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_workflows()
        self._upgrade_legacy_models()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(str(self.path), timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            yield connection
        finally:
            connection.close()

    def _init_schema(self) -> None:
        with self.connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    data TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    objective TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    result TEXT,
                    node_states TEXT,
                    error TEXT,
                    trigger TEXT NOT NULL DEFAULT 'manual'
                );
                CREATE TABLE IF NOT EXISTS run_snapshots (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id),
                    workflow TEXT NOT NULL,
                    objective TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approval_checkpoints (
                    run_id TEXT PRIMARY KEY REFERENCES runs(id),
                    approval_id TEXT NOT NULL UNIQUE REFERENCES approvals(id),
                    deadline REAL NOT NULL,
                    state TEXT NOT NULL,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    ts TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    node_id TEXT,
                    message TEXT NOT NULL,
                    data TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, seq);
                CREATE INDEX IF NOT EXISTS idx_runs_workflow ON runs(workflow_id, started_at);
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'business',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    metadata TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope, created_at);
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    decision TEXT,
                    note TEXT,
                    created_at TEXT NOT NULL,
                    decided_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_approvals_run ON approvals(run_id, status);
                CREATE TABLE IF NOT EXISTS workflow_versions (
                    version INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    data TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT 'autosave',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_versions_workflow ON workflow_versions(workflow_id, version DESC);
            """)

    def _seed_workflows(self) -> None:
        with self.connect() as connection:
            count = connection.execute('SELECT COUNT(*) AS n FROM workflows').fetchone()['n']
        if count:
            return
        for builder in (expense_workflow, invoice_workflow, customer_workflow, blank_workflow):
            workflow = builder()
            if workflow.get('template') == 'blank':
                workflow['name'] = 'Blank canvas'
                workflow['description'] = 'Start with a trigger and build a new autonomous process.'
            self.save_workflow(workflow, workflow_id=workflow['id'])

    def _upgrade_legacy_models(self) -> int:
        """Blank the old llama3.2 default so nodes auto-select an installed model."""
        updated = 0
        with self.connect() as connection:
            rows = connection.execute('SELECT id, data FROM workflows').fetchall()
            for row in rows:
                data = _loads(row['data'], None)
                if not isinstance(data, dict):
                    continue
                changed = False
                for node in data.get('nodes', []):
                    if not isinstance(node, dict) or node.get('type') not in {'ai_agent', 'ai_model'}:
                        continue
                    config = node.get('config')
                    if isinstance(config, dict) and str(config.get('model') or '').strip() == 'llama3.2':
                        config['model'] = ''
                        changed = True
                if changed:
                    connection.execute('UPDATE workflows SET data = ? WHERE id = ?', (_json(data), row['id']))
                    updated += 1
            if updated:
                connection.commit()
        return updated

    @staticmethod
    def _workflow_summary(row: sqlite3.Row) -> dict[str, Any]:
        data = _loads(row['data'], {})
        return {
            'id': row['id'],
            'name': row['name'],
            'description': row['description'],
            'updated_at': row['updated_at'],
            'created_at': row['created_at'],
            'node_count': len(data.get('nodes', [])),
            'edge_count': len(data.get('edges', [])),
            'template': data.get('template', 'custom'),
        }

    def list_workflows(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute('SELECT * FROM workflows ORDER BY updated_at DESC').fetchall()
        return [self._workflow_summary(row) for row in rows]

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM workflows WHERE id = ?', (workflow_id,)).fetchone()
        if not row:
            return None
        data = _loads(row['data'], {})
        data['id'] = row['id']
        data['name'] = row['name']
        data['description'] = row['description']
        data['created_at'] = row['created_at']
        data['updated_at'] = row['updated_at']
        return data

    def _record_version(
        self,
        connection: sqlite3.Connection,
        workflow_id: str,
        data: dict[str, Any],
        now: str,
        checkpoint: bool,
        reason: str,
    ) -> None:
        latest = connection.execute(
            'SELECT version, data, created_at FROM workflow_versions WHERE workflow_id = ? ORDER BY version DESC LIMIT 1',
            (workflow_id,),
        ).fetchone()
        payload = _json(data)
        if latest and latest['data'] == payload:
            return
        if latest and not checkpoint:
            try:
                elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(latest['created_at'])
            except ValueError:
                elapsed = timedelta.max
            if elapsed < timedelta(seconds=45):
                return
        version = int(latest['version']) + 1 if latest else 1
        connection.execute(
            'INSERT INTO workflow_versions (workflow_id, name, data, reason, created_at) VALUES (?, ?, ?, ?, ?)',
            (workflow_id, str(data.get('name') or 'Untitled workflow')[:120], payload, (reason or 'autosave')[:40], now),
        )
        connection.execute(
            """
            DELETE FROM workflow_versions
            WHERE workflow_id = ? AND version NOT IN (
                SELECT version FROM workflow_versions
                WHERE workflow_id = ? ORDER BY version DESC LIMIT 50
            )
            """,
            (workflow_id, workflow_id),
        )

    def save_workflow(
        self,
        workflow: dict[str, Any],
        workflow_id: str | None = None,
        checkpoint: bool = False,
        reason: str = 'autosave',
    ) -> dict[str, Any]:
        clean = validate_workflow(workflow)
        target_id = workflow_id or clean.get('id') or f'wf-{uuid.uuid4().hex[:10]}'
        target_id = re.sub(r'[^A-Za-z0-9_-]', '-', str(target_id))[:80] or f'wf-{uuid.uuid4().hex[:10]}'
        clean['id'] = target_id
        now = utc_now()
        with self.connect() as connection:
            existing = connection.execute('SELECT created_at FROM workflows WHERE id = ?', (target_id,)).fetchone()
            created_at = existing['created_at'] if existing else now
            connection.execute("""
                INSERT INTO workflows (id, name, description, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    data = excluded.data,
                    updated_at = excluded.updated_at
            """, (target_id, clean['name'], clean.get('description', ''), _json(clean), created_at, now))
            if existing:
                self._record_version(connection, target_id, clean, now, checkpoint, reason)
            connection.commit()
        return self.get_workflow(target_id) or clean

    def create_workflow(self, workflow: dict[str, Any]) -> dict[str, Any]:
        clean = validate_workflow(workflow)
        requested = str(workflow.get('id') or '').strip()
        target_id = requested or f'wf-{uuid.uuid4().hex[:10]}'
        with self.connect() as connection:
            exists = connection.execute('SELECT 1 FROM workflows WHERE id = ?', (target_id,)).fetchone()
        if exists:
            target_id = f'wf-{uuid.uuid4().hex[:10]}'
        return self.save_workflow(clean, workflow_id=target_id)

    def update_workflow(
        self,
        workflow_id: str,
        workflow: dict[str, Any],
        checkpoint: bool = False,
        reason: str = 'autosave',
    ) -> dict[str, Any] | None:
        if not self.get_workflow(workflow_id):
            return None
        return self.save_workflow(workflow, workflow_id=workflow_id, checkpoint=checkpoint, reason=reason)

    def list_workflow_versions(self, workflow_id: str, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                'SELECT version, name, data, reason, created_at FROM workflow_versions WHERE workflow_id = ? ORDER BY version DESC LIMIT ?',
                (workflow_id, max(1, min(50, int(limit or 30)))),
            ).fetchall()
        versions: list[dict[str, Any]] = []
        for row in rows:
            data = _loads(row['data'], {})
            versions.append({
                'version': int(row['version']),
                'name': row['name'],
                'reason': row['reason'],
                'created_at': row['created_at'],
                'node_count': len(data.get('nodes', [])),
                'edge_count': len(data.get('edges', [])),
            })
        return versions

    def restore_workflow_version(self, workflow_id: str, version: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                'SELECT data FROM workflow_versions WHERE workflow_id = ? AND version = ?',
                (workflow_id, int(version)),
            ).fetchone()
        if not row:
            return None
        data = _loads(row['data'], None)
        if not isinstance(data, dict):
            return None
        data['id'] = workflow_id
        return self.save_workflow(
            data,
            workflow_id=workflow_id,
            checkpoint=True,
            reason=f'restore v{int(version)}',
        )

    def delete_workflow(self, workflow_id: str) -> bool:
        with self.connect() as connection:
            connection.execute('DELETE FROM workflow_versions WHERE workflow_id = ?', (workflow_id,))
            cursor = connection.execute('DELETE FROM workflows WHERE id = ?', (workflow_id,))
            connection.commit()
        return cursor.rowcount > 0

    def create_run(self, workflow_id: str, workflow_name: str, objective: str, trigger: str = 'manual', *, workflow: dict[str, Any] | None = None) -> dict[str, Any]:
        run_id = f'run-{uuid.uuid4().hex[:12]}'
        now = utc_now()
        with self.connect() as connection:
            connection.execute("""
                INSERT INTO runs (id, workflow_id, workflow_name, status, objective, started_at, node_states, trigger)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (run_id, workflow_id, workflow_name, 'queued', objective, now, '{}', trigger))
            if workflow is not None:
                connection.execute('INSERT INTO run_snapshots VALUES (?, ?, ?)', (run_id, _json(workflow), objective))
            connection.commit()
        return {'id': run_id, 'status': 'queued', 'started_at': now}

    def get_run_snapshot(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT workflow, objective FROM run_snapshots WHERE run_id = ?', (run_id,)).fetchone()
        return {'workflow': json.loads(row['workflow']), 'objective': row['objective']} if row else None

    def update_run(self, run_id: str, **fields: Any) -> None:
        allowed = {'status', 'finished_at', 'result', 'node_states', 'error', 'objective'}
        updates: list[str] = []
        values: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            updates.append(f'{key} = ?')
            values.append(_json(value) if key in {'result', 'node_states'} and value is not None else value)
        if not updates:
            return
        values.append(run_id)
        set_clause = ', '.join(updates)
        with self.connect() as connection:
            connection.execute(f'UPDATE runs SET {set_clause} WHERE id = ?', values)
            connection.commit()

    def get_run(self, run_id: str, include_events: bool = True, after_seq: int = 0) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM runs WHERE id = ?', (run_id,)).fetchone()
            if not row:
                return None
            events = []
            if include_events:
                rows = connection.execute(
                    'SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq ASC',
                    (run_id, max(0, int(after_seq))),
                ).fetchall()
                events = [
                    {
                        'seq': item['seq'],
                        'ts': item['ts'],
                        'kind': item['kind'],
                        'node_id': item['node_id'],
                        'message': item['message'],
                        'data': _loads(item['data'], None),
                    }
                    for item in rows
                ]
            approvals = connection.execute(
                'SELECT * FROM approvals WHERE run_id = ? ORDER BY created_at DESC', (run_id,)
            ).fetchall()
        return {
            'id': row['id'],
            'workflow_id': row['workflow_id'],
            'workflow_name': row['workflow_name'],
            'status': row['status'],
            'objective': row['objective'],
            'started_at': row['started_at'],
            'finished_at': row['finished_at'],
            'result': _loads(row['result'], None),
            'node_states': _loads(row['node_states'], {}),
            'error': row['error'],
            'trigger': row['trigger'],
            'events': events,
            'approvals': [dict(item) for item in approvals],
        }

    def list_runs(self, workflow_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as connection:
            if workflow_id:
                rows = connection.execute('SELECT * FROM runs WHERE workflow_id = ? ORDER BY started_at DESC LIMIT ?', (workflow_id, limit)).fetchall()
            else:
                rows = connection.execute('SELECT * FROM runs ORDER BY started_at DESC LIMIT ?', (limit,)).fetchall()
        return [
            {
                'id': row['id'],
                'workflow_id': row['workflow_id'],
                'workflow_name': row['workflow_name'],
                'status': row['status'],
                'objective': row['objective'],
                'started_at': row['started_at'],
                'finished_at': row['finished_at'],
                'error': row['error'],
            }
            for row in rows
        ]

    def add_event(self, run_id: str, kind: str, message: str, node_id: str | None = None, data: Any = None) -> int:
        ts = utc_now()
        with self.connect() as connection:
            next_row = connection.execute('SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM events WHERE run_id = ?', (run_id,)).fetchone()
            seq = int(next_row['next'])
            connection.execute(
                'INSERT INTO events (run_id, seq, ts, kind, node_id, message, data) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (run_id, seq, ts, kind, node_id, str(message)[:4000], _json(data) if data is not None else None),
            )
            connection.commit()
        return seq

    def add_memory(self, title: str, content: str, scope: str = 'business', tags: list[str] | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        memory_id = f'mem-{uuid.uuid4().hex[:10]}'
        created_at = utc_now()
        title = (title or 'Untitled memory').strip()[:180]
        content = str(content or '').strip()
        if not content:
            raise ValueError('Memory content cannot be empty')
        content = content[:200_000]
        tags_text = ', '.join(str(tag)[:40] for tag in (tags or []) if str(tag).strip())
        with self.connect() as connection:
            connection.execute(
                'INSERT INTO memories (id, scope, title, content, tags, metadata, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (memory_id, (scope or 'business')[:80], title, content, tags_text, _json(metadata or {}), created_at),
            )
            connection.commit()
        return {'id': memory_id, 'scope': scope, 'title': title, 'content': content, 'tags': tags_text, 'created_at': created_at}

    @staticmethod
    def _tokens(text: str) -> set[str]:
        stop = {'the', 'and', 'for', 'with', 'that', 'this', 'from'}
        return {token for token in re.findall(r'[a-z0-9]{3,}', text.lower()) if token not in stop}

    def search_memories(self, query: str = '', scope: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
        limit = max(1, min(50, int(limit or 8)))
        with self.connect() as connection:
            if scope:
                rows = connection.execute('SELECT * FROM memories WHERE scope = ? ORDER BY created_at DESC LIMIT 300', (scope,)).fetchall()
            else:
                rows = connection.execute('SELECT * FROM memories ORDER BY created_at DESC LIMIT 300').fetchall()
        query_tokens = self._tokens(query)
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            item = dict(row)
            item['metadata'] = _loads(item.get('metadata'), {})
            if not query_tokens:
                scored.append((0.1, item))
                continue
            title_tokens = self._tokens(item['title'])
            content_tokens = self._tokens(item['content'][:6000])
            tag_tokens = self._tokens(item['tags'])
            overlap = query_tokens & (title_tokens | content_tokens | tag_tokens)
            if not overlap:
                continue
            score = len(query_tokens & title_tokens) * 4 + len(query_tokens & tag_tokens) * 2 + len(overlap)
            item['snippet'] = item['content'][:420]
            scored.append((float(score), item))
        scored.sort(key=lambda pair: (pair[0], pair[1]['created_at']), reverse=True)
        results = []
        for score, item in scored[:limit]:
            item['score'] = round(score, 2)
            results.append(item)
        return results

    def list_memories(self, limit: int = 50, scope: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(200, limit))
        with self.connect() as connection:
            if scope:
                rows = connection.execute('SELECT * FROM memories WHERE scope = ? ORDER BY created_at DESC LIMIT ?', (scope, limit)).fetchall()
            else:
                rows = connection.execute('SELECT * FROM memories ORDER BY created_at DESC LIMIT ?', (limit,)).fetchall()
        return [{**dict(row), 'metadata': _loads(row['metadata'], {})} for row in rows]

    def delete_memory(self, memory_id: str) -> bool:
        with self.connect() as connection:
            cursor = connection.execute('DELETE FROM memories WHERE id = ?', (memory_id,))
            connection.commit()
        return cursor.rowcount > 0

    def park_approval(self, run_id: str, node_id: str, prompt: str, deadline: float,
                      checkpoint: dict[str, Any], node_states: dict[str, Any]) -> None:
        approval_id = f'ap-{uuid.uuid4().hex[:10]}'
        now = utc_now()
        data = _json(checkpoint)
        with self.connect() as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute(
                'INSERT INTO approvals (id, run_id, node_id, prompt, status, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                (approval_id, run_id, node_id, prompt, 'pending', now),
            )
            connection.execute(
                'INSERT OR REPLACE INTO approval_checkpoints VALUES (?, ?, ?, ?, ?)',
                (run_id, approval_id, deadline, 'waiting', data),
            )
            connection.execute("UPDATE runs SET status = 'waiting_approval', node_states = ? WHERE id = ?",
                               (_json(node_states), run_id))
            connection.execute("""
                INSERT INTO events (run_id, seq, ts, kind, node_id, message, data)
                SELECT ?, COALESCE(MAX(seq), 0) + 1, ?, 'approval_required', ?, ?, ?
                FROM events WHERE run_id = ?
            """, (run_id, now, node_id, prompt[:4000], _json({'approval_id': approval_id}), run_id))

    def waiting_approval_runs(self) -> list[str]:
        with self.connect() as connection:
            rows = connection.execute("SELECT run_id FROM approval_checkpoints WHERE state = 'waiting'").fetchall()
        return [row['run_id'] for row in rows]

    def approval_deadline(self, run_id: str) -> float | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT deadline FROM approval_checkpoints WHERE run_id = ? AND state = 'waiting'", (run_id,),
            ).fetchone()
        return row['deadline'] if row else None

    def record_approval_decision(self, approval_id: str, decision: str, note: str, now: float) -> dict[str, Any] | None:
        with self.connect() as connection, connection:
            changed = connection.execute("""
                UPDATE approvals SET status = ?, decision = ?, note = ?, decided_at = ?
                WHERE id = ? AND status = 'pending' AND EXISTS (
                    SELECT 1 FROM approval_checkpoints
                    WHERE approval_id = ? AND state = 'waiting' AND deadline > ?
                )
            """, (decision, decision, note[:1000], utc_now(), approval_id, approval_id, now)).rowcount
            if not changed:
                return None
            return dict(connection.execute('SELECT * FROM approvals WHERE id = ?', (approval_id,)).fetchone())

    def claim_approval(self, run_id: str, now: float) -> tuple[dict[str, Any], dict[str, Any]] | None:
        with self.connect() as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute("""
                SELECT c.data, c.deadline, a.* FROM approval_checkpoints c JOIN approvals a ON a.id = c.approval_id
                WHERE c.run_id = ? AND c.state = 'waiting'
            """, (run_id,)).fetchone()
            if not row or (row['status'] == 'pending' and row['deadline'] > now):
                return None
            approval = dict(row)
            data = json.loads(approval.pop('data'))
            approval.pop('deadline')
            if row['status'] == 'pending':
                note = 'Approval timed out'
                connection.execute("""
                    UPDATE approvals SET status = 'rejected', decision = 'rejected', note = ?, decided_at = ? WHERE id = ?
                """, (note, utc_now(), row['id']))
                approval.update(status='rejected', decision='rejected', note=note, timed_out=True)
            connection.execute("UPDATE approval_checkpoints SET state = 'claimed' WHERE run_id = ?", (run_id,))
            connection.execute("UPDATE runs SET status = 'running' WHERE id = ?", (run_id,))
            return data, approval

    def cancel_waiting_approval(self, run_id: str, message: str = 'Run cancelled by user') -> bool:
        with self.connect() as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            row = connection.execute(
                "SELECT approval_id FROM approval_checkpoints WHERE run_id = ? AND state = 'waiting'", (run_id,),
            ).fetchone()
            if not row:
                return False
            connection.execute("""
                UPDATE approvals SET status = 'cancelled', note = ?, decided_at = ? WHERE id = ? AND status = 'pending'
            """, (message, utc_now(), row['approval_id']))
            connection.execute('DELETE FROM approval_checkpoints WHERE run_id = ?', (run_id,))
            connection.execute("UPDATE runs SET status = 'cancelled', finished_at = ?, error = ? WHERE id = ?",
                               (utc_now(), message, run_id))
            return True

    def recover_approval_checkpoints(self) -> None:
        # A claimed worker may have performed side effects. Never auto-replay it.
        with self.connect() as connection, connection:
            connection.execute('BEGIN IMMEDIATE')
            now = utc_now()
            connection.execute("""
                UPDATE runs SET status = 'failed', finished_at = ?, error = ?
                WHERE status = 'running' AND id IN (SELECT run_id FROM approval_checkpoints WHERE state = 'claimed')
            """, (now, 'Execution interrupted after an approval was claimed; inspect outputs before retrying.',))
            connection.execute("""
                INSERT INTO events (run_id, seq, ts, kind, message)
                SELECT c.run_id, COALESCE((SELECT MAX(e.seq) FROM events e WHERE e.run_id = c.run_id), 0) + 1,
                       ?, 'run_failed', r.error
                FROM approval_checkpoints c JOIN runs r ON r.id = c.run_id
                WHERE c.state = 'claimed' AND r.finished_at = ? AND r.status = 'failed'
            """, (now, now))
            connection.execute("DELETE FROM approval_checkpoints WHERE state = 'claimed'")
            # Old versions persisted approvals but had no execution cursor to resume them.
            connection.execute("""
                UPDATE approvals SET status = 'cancelled', decided_at = ?, note = 'Interrupted before durable approval support'
                WHERE status = 'pending' AND id NOT IN (SELECT approval_id FROM approval_checkpoints)
            """, (now,))
            connection.execute("""
                UPDATE runs SET status = 'failed', finished_at = ?, error = 'Approval has no recoverable checkpoint'
                WHERE status = 'waiting_approval' AND id NOT IN (SELECT run_id FROM approval_checkpoints)
            """, (now,))

    def clear_claimed_approval(self, run_id: str) -> None:
        with self.connect() as connection, connection:
            connection.execute("""
                DELETE FROM approval_checkpoints WHERE run_id = ? AND state = 'claimed'
                AND EXISTS (SELECT 1 FROM runs WHERE id = ? AND finished_at IS NOT NULL)
            """, (run_id, run_id))

    def create_approval(self, run_id: str, node_id: str, prompt: str) -> dict[str, Any]:
        approval_id = f'ap-{uuid.uuid4().hex[:10]}'
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                'INSERT INTO approvals (id, run_id, node_id, prompt, status, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                (approval_id, run_id, node_id, prompt, 'pending', now),
            )
            connection.commit()
        return {'id': approval_id, 'run_id': run_id, 'node_id': node_id, 'prompt': prompt, 'status': 'pending', 'created_at': now}

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM approvals WHERE id = ?', (approval_id,)).fetchone()
        return dict(row) if row else None

    def pending_approval(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute('SELECT * FROM approvals WHERE run_id = ? AND status = ? ORDER BY created_at DESC LIMIT 1', (run_id, 'pending')).fetchone()
        return dict(row) if row else None

    def decide_approval(self, approval_id: str, decision: str, note: str = '') -> dict[str, Any] | None:
        if decision not in {'approved', 'rejected'}:
            raise ValueError('Decision must be approved or rejected')
        now = utc_now()
        with self.connect() as connection:
            connection.execute(
                'UPDATE approvals SET status = ?, decision = ?, note = ?, decided_at = ? WHERE id = ? AND status = ?',
                (decision, decision, note[:1000], now, approval_id, 'pending'),
            )
            connection.commit()
            row = connection.execute('SELECT * FROM approvals WHERE id = ?', (approval_id,)).fetchone()
        return dict(row) if row else None

    def stats(self) -> dict[str, Any]:
        with self.connect() as connection:
            workflows = connection.execute('SELECT COUNT(*) AS n FROM workflows').fetchone()['n']
            runs = connection.execute('SELECT COUNT(*) AS n FROM runs').fetchone()['n']
            memories = connection.execute('SELECT COUNT(*) AS n FROM memories').fetchone()['n']
            completed = connection.execute('SELECT COUNT(*) AS n FROM runs WHERE status = ?', ('completed',)).fetchone()['n']
        return {'workflows': workflows, 'runs': runs, 'memories': memories, 'completed_runs': completed, 'db': str(self.path)}
