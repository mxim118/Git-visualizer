"""R070-01: owner routing and atomic cross-tab reservations."""

from threading import Event

from git_visualizer.presentation.workers.task_runner import ResourceKey, TaskRunner
from tests.unit.test_task_runner import wait_for


def test_read_keys_and_owner_generations_are_isolated(qt_app):
    runner = TaskRunner(max_thread_count=2)
    a, b = runner.scope(), runner.scope()
    a.generation = b.generation = 1
    gate = Event()
    try:
        x = a.submit(lambda: gate.wait(5), key="load:1", name="load-workspace")
        y = b.submit(lambda: 42, key="load:1", name="load-workspace")
        assert x is not None and y is not None
        assert x.context_token[0] != y.context_token[0]
        assert x.context_token[1] == y.context_token[1] == 1
        assert a.active_tasks() == (x,)
        assert b.active_tasks() == (y,)
        assert a.submit(lambda: None, key="load:1") is None
        wait_for(lambda: y.is_finished, qt_app)
        assert not b.active_tasks()
        assert a.active_tasks() == (x,)
    finally:
        gate.set()
        wait_for(lambda: not runner.active_tasks(), qt_app)


def test_common_worktree_and_global_keys_are_reserved_until_finished(qt_app):
    runner = TaskRunner(max_thread_count=3)
    a, linked, independent = runner.scope(), runner.scope(), runner.scope()
    gate = Event()
    k1 = ResourceKey(resources=("worktree:a","common:x"))
    k2 = ResourceKey(resources=("worktree:b","common:x"))
    k3 = ResourceKey(resources=("worktree:c","common:y"))
    global_key = ResourceKey(resources=("worktree:c","common:y"), exclusive=True)
    try:
        first = a.submit(lambda: gate.wait(5), key=k1)
        assert first is not None and a.has_writes()
        assert linked.is_running(k2)
        assert linked.submit(lambda: None, key=k2) is None
        assert independent.submit(lambda: None, key=global_key) is None
        other = independent.submit(lambda: 1, key=k3)
        assert other is not None
        wait_for(lambda: other.is_finished, qt_app)
        assert a.has_writes() and not independent.has_writes()
        gate.set()
        wait_for(lambda: first.is_finished, qt_app)
        exclusive = independent.submit(lambda: 1, key=global_key)
        assert exclusive is not None
        assert a.submit(lambda: None, key=k1) is None
        wait_for(lambda: exclusive.is_finished, qt_app)
    finally:
        gate.set()
        wait_for(lambda: not runner.active_tasks(), qt_app)


def test_identity_guard_runs_under_reservation_and_refuses_work(qt_app):
    runner = TaskRunner()
    a, b = runner.scope(), runner.scope()
    called = []
    def verify():
        raise ValueError("identity changed")
    key = ResourceKey(resources=("worktree:a","common:x"), validate=verify)
    task = a.submit(lambda: called.append("write"), key=key)
    assert task is not None
    assert b.submit(lambda: None, key=key) is None
    wait_for(lambda: task.is_finished, qt_app)
    assert called == []
    assert b.submit(lambda: called.append("new"), key=ResourceKey(resources=key.resources))
    wait_for(lambda: not runner.active_tasks(), qt_app)
    assert called == ["new"]
