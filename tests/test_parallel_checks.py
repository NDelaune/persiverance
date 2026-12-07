from threading import Barrier, Event, Lock
import unittest

from backend.catalog import NODE_TYPE_MAP
from backend.parallel_checks import MAX_PARALLEL_CHECKS, ready_parallel_prefix, run_parallel_checks


def _node(node_id, *, node_type="testing", **config):
    return {"id": node_id, "type": node_type, "config": {"parallel": True, **config}}


class ParallelChecksTests(unittest.TestCase):
    def test_ready_prefix_stops_at_first_ineligible_node(self):
        first = _node("first")
        second = _node("second")
        third = _node("third")
        assert ready_parallel_prefix([first, second, third]) == [first, second]
        for ineligible in [
            _node("file", node_type="file"),
            _node("store", node_type="memory"),
            _node("serial", parallel=False),
            _node("no-opt-in", parallel=None),
            _node("string-bool", parallel="true"),
            _node("int-bool", parallel=1),
            _node("global-primary", expression="outputs.get('first')"),
            _node("global-named", checks='[{"expression": "len(outputs) > 1"}]'),
            _node("global-list", checks=[{"expression": "outputs"}]),
            _node("invalid-expression", expression="outputs["),
        ]:
            assert ready_parallel_prefix(iter([first, ineligible, third])) == [first]
            assert ready_parallel_prefix([ineligible, first]) == []

        local = _node("literal", expression="input.get('outputs')", checks=[{"expression": "objective"}])
        assert ready_parallel_prefix([local]) == [local]


    def test_parallel_callbacks_overlap_with_two_worker_cap_and_results_stay_ordered(self):
        nodes = [_node(str(i)) for i in range(6)]
        pair_started = Barrier(2, timeout=3)
        second_finished_work = Event()
        lock = Lock()
        active = peak = 0
        completion = []

        def check(node):
            nonlocal active, peak
            identifier = node["id"]
            with lock:
                active += 1
                peak = max(active, peak)
            try:
                if identifier in {"0", "1"}:
                    pair_started.wait()
                if identifier == "0":
                    assert second_finished_work.wait(timeout=3)
                with lock:
                    completion.append(identifier)
                if identifier == "1":
                    second_finished_work.set()
                return identifier
            finally:
                with lock:
                    active -= 1

        outcomes = run_parallel_checks(nodes, check)
        assert peak == MAX_PARALLEL_CHECKS == 2
        assert completion.index("1") < completion.index("0")
        assert [outcome.value for outcome in outcomes] == [node["id"] for node in nodes]
        assert all(outcome.error is None for outcome in outcomes)
        assert max(outcomes[0].started_ns, outcomes[1].started_ns) < min(outcomes[0].finished_ns, outcomes[1].finished_ns)
        assert all(outcome.started_ns <= outcome.finished_ns for outcome in outcomes)


    def test_callback_error_is_isolated_and_ordered(self):
        nodes = [_node("before"), _node("error"), _node("after")]

        def check(node):
            if node["id"] == "error":
                raise RuntimeError("failed check")
            return node["id"]

        outcomes = run_parallel_checks(nodes, check)
        assert [outcome.node["id"] for outcome in outcomes] == ["before", "error", "after"]
        assert [outcome.value for outcome in outcomes] == ["before", None, "after"]
        assert [str(outcome.error) if outcome.error else None for outcome in outcomes] == [None, "failed check", None]


    def test_rejects_ineligible_batch_without_running_any_callback(self):
        called = []
        assert run_parallel_checks([], called.append) == []
        with self.assertRaisesRegex(ValueError, "opt-in"):
            run_parallel_checks([_node("ready"), _node("file", node_type="file")], called.append)
        assert called == []


    def test_catalog_opt_in_defaults_to_off(self):
        testing = NODE_TYPE_MAP["testing"]
        assert testing["defaultConfig"]["parallel"] is False
        assert next(field for field in testing["fields"] if field["key"] == "parallel")["type"] == "toggle"
