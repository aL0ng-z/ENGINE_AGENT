"""SSE 游标、并发顺序、慢订阅者及只读恢复合同。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from engine_agent.web.factory import create_app
from engine_agent.web.services.progress import ProgressBroker


def test_publish_order_matches_backlog_for_concurrent_publishers():
    entered, release, second_entered = Event(), Event(), Event()

    class ControlledBroker(ProgressBroker):
        @staticmethod
        def _put(target, serialized, **kwargs):
            if json.loads(serialized).get("message") == "first":
                entered.set()
                assert release.wait(3)
            return ProgressBroker._put(target, serialized, **kwargs)

    broker = ControlledBroker()
    queue = broker.subscribe("s", "t")

    def second():
        second_entered.set()
        broker.publish("s", {"message": "second"}, turn_id="t")

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(broker.publish, "s", {"message": "first"}, turn_id="t")
        assert entered.wait(3)
        two = pool.submit(second)
        try:
            assert second_entered.wait(3)
        finally:
            release.set()
        one.result(timeout=3)
        two.result(timeout=3)
    observed = [json.loads(queue.get_nowait()) for _ in range(2)]
    backlog = [json.loads(item) for item in broker.backlogs[("s", "t")]]
    assert observed == backlog
    assert [item["sequence"] for item in observed] == [1, 2]


def test_cursor_replays_only_new_frames_and_detects_gap():
    broker = ProgressBroker()
    for index in range(105):
        broker.publish("s", {"type": "progress", "message": str(index)}, turn_id="t")
    resumed = broker.subscribe("s", "t", after=103)
    assert [json.loads(resumed.get_nowait())["sequence"] for _ in range(2)] == [104, 105]
    assert resumed.empty()
    stale = broker.subscribe("s", "t", after=1)
    assert json.loads(stale.get_nowait())["type"] == "resync_required"
    assert stale.empty()


def test_slow_consumer_has_gap_signal_and_terminal_is_retained():
    broker = ProgressBroker(max_events=1)
    slow, fast = broker.subscribe("s", "t"), broker.subscribe("s", "t")
    broker.publish("s", {"type": "progress"}, turn_id="t")
    fast.get_nowait()
    broker.publish("s", {"type": "progress"}, turn_id="t")
    assert json.loads(slow.get_nowait())["type"] == "resync_required"
    assert json.loads(fast.get_nowait())["sequence"] == 2
    broker.publish("s", {"type": "complete"}, turn_id="t")
    assert json.loads(slow.get_nowait())["type"] == "complete"
    assert broker.snapshot("s", "t")["terminal_event"]["sequence"] == 3


def test_snapshot_is_read_only_and_validates_turn_ownership(isolated_container):
    container = isolated_container
    registry = container.session_registry
    memory = registry.get("snapshot-session")
    registry.save("snapshot-session")
    container.session_repository.begin_turn("snapshot-session", "snapshot-turn", status="running")
    before = memory.snapshot()
    app = create_app({"TESTING": True}, container=container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    services.progress.publish("snapshot-session", {"type": "progress"}, turn_id="snapshot-turn")
    response = app.test_client().get(
        "/api/progress/snapshot-session/snapshot?turn_id=snapshot-turn"
    )
    assert response.status_code == 200
    assert response.get_json()["cursor"] == 1
    assert response.get_json()["turn_status"] == "running"
    assert registry.get("snapshot-session") is memory
    assert memory.snapshot() == before
    assert container.session_repository.get_turn("snapshot-turn")["status"] == "running"
    assert (
        app.test_client().get("/api/progress/other/snapshot?turn_id=snapshot-turn").status_code
        == 404
    )


def test_sse_id_and_last_event_id_resume_without_replaying(isolated_container):
    app = create_app(container=isolated_container, initialize=False)
    broker = app.extensions["engine_agent.web_services"].progress
    broker.publish("s", {"type": "progress"}, turn_id="t")
    broker.publish("s", {"type": "complete"}, turn_id="t")
    response = app.test_client().get(
        "/api/progress/s?turn_id=t", headers={"Last-Event-ID": "1"}, buffered=True
    )
    text = response.get_data(as_text=True)
    assert "id: 2\n" in text
    assert "id: 1\n" not in text
    assert text.count("data:") == 1


def test_snapshot_filters_simulations_before_public_projection(isolated_container):
    container = isolated_container
    repository = container.session_repository
    expected = {}
    for session_id, turn_id in (("owner", "turn_one"), ("owner", "turn_two"), ("other", "turn_other")):
        repository.begin_turn(session_id, turn_id, status="running")
        run = container.run_manager.start(
            session_id=session_id,
            turn_id=turn_id,
            execution_id=turn_id,
            design_task_id=turn_id,
            scheme_index=1,
            design_version=1,
            kind="cfd",
        )
        expected[turn_id] = run.run_id
    app = create_app({"TESTING": True}, container=container, initialize=False)
    from engine_agent.web.services.simulation_runs import project_simulation_runs

    services = app.extensions["engine_agent.web_services"]
    client = app.test_client()
    snapshot = client.get("/api/progress/owner/snapshot?turn_id=turn_one")
    assert snapshot.status_code == 200
    assert [run["run_id"] for run in snapshot.json["simulation_runs"]] == [expected["turn_one"]]
    all_runs = project_simulation_runs(services, "owner")
    assert {run["run_id"] for run in all_runs} == {expected["turn_one"], expected["turn_two"]}
    assert all("turn_id" not in run for run in all_runs)


def test_terminal_channels_expire_without_touching_live_subscribers():
    now = [0.0]
    broker = ProgressBroker(clock=lambda: now[0])
    old = broker.subscribe("old", "turn")
    live = broker.subscribe("live", "turn")
    broker.publish("old", {"type": "complete"}, turn_id="turn")
    broker.publish("live", {"type": "complete"}, turn_id="turn")
    broker.remove("old", old, turn_id="turn")
    now[0] = 301.0
    broker.subscribe("new", "turn")
    assert ("old", "turn") not in broker.backlogs
    assert broker.snapshot("old", "turn")["cursor"] == 0
    assert ("live", "turn") in broker.backlogs
    assert json.loads(live.get_nowait())["type"] == "complete"
