from datetime import datetime, timezone
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine

from app import database
from app.api import compute
from app.main import app_error_handler
from app.models.compute import ComputeConnection, ComputePowerSchedule
from app.providers.compute import ComputeError, ComputeInstance, InstancePage
from app.services import compute_power_scheduler as scheduler, compute_service
from app.shared.errors import AppError


@pytest.fixture
def setup_scheduler(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'scheduler.db'}")
    monkeypatch.setattr(database, "engine", engine)
    database._apply_migrations()
    with Session(engine) as session:
        session.add(ComputeConnection(id="conn", name="test", credential_id="mock"))
        session.commit()

    state = SimpleNamespace(now=1_800_000_000, instance="Stopped", spot=False, calls=[], uncertain=False)
    clock = SimpleNamespace(time=lambda: state.now)
    monkeypatch.setattr(compute, "time", clock)
    monkeypatch.setattr(compute_service, "time", clock)
    monkeypatch.setattr(scheduler, "time", clock)
    monkeypatch.setattr(compute_service, "query_instances", lambda *_args, **_kwargs: InstancePage(total=1, instances=[
        ComputeInstance(instance_id="gpu", state=state.instance, is_spot=state.spot, region="r", zone="z"),
    ]))

    def power(action):
        state.calls.append(action)
        if state.uncertain:
            raise ComputeError("COMPUTE_OPERATION_UNKNOWN")

    monkeypatch.setattr(compute_service, "build_client", lambda _row: SimpleNamespace(
        start_instance=lambda **_kwargs: power("start"), stop_instance=lambda **_kwargs: power("stop"),
    ))

    def get_session():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.add_exception_handler(AppError, app_error_handler)
    app.include_router(compute.router)
    app.dependency_overrides[database.get_session] = get_session
    with TestClient(app) as client:
        yield client, state, engine
    engine.dispose()


ROOT = "/compute/connections/conn/power-schedules"


def at(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def run_worker():
    scheduler.run_due(Event(), compute.execute_schedule)


def schedules(client):
    return {row["action"]: row for row in client.get(ROOT, params={"instance_id": "gpu"}).json()["data"]}


def test_busy_shutdown_is_deferred_and_can_run_after_drain(setup_scheduler, monkeypatch):
    client, state, _ = setup_scheduler
    state.instance = "Running"
    assert client.post(ROOT, json={"instance_id": "gpu", "stop_at": at(state.now + 30)}).status_code == 201

    def busy(*_):
        raise compute_service.cloud_gpu.InstanceBusy("等待配音完成")

    monkeypatch.setattr(compute_service.cloud_gpu, "reserve_shutdown", busy)
    state.now += 30
    run_worker()
    assert not state.calls
    assert schedules(client)["stop"]["status"] == "pending"
    assert schedules(client)["stop"]["result"] == "等待配音完成"

    monkeypatch.setattr(compute_service.cloud_gpu, "reserve_shutdown", lambda *_: None)
    state.now += 5
    run_worker()
    assert state.calls == ["stop"]
    assert schedules(client)["stop"]["status"] == "accepted"


def test_due_operations_are_claimed_once_and_results_persist(setup_scheduler):
    client, state, _ = setup_scheduler
    start, stop = state.now + 30, state.now + 120
    payload = {"instance_id": "gpu", "start_at": at(start), "stop_at": at(stop)}
    assert client.post(ROOT, json=payload).status_code == 201
    assert client.post(ROOT, json=payload).status_code == 409
    run_worker()
    assert not state.calls

    state.now = start
    run_worker()
    run_worker()
    assert state.calls == ["start"]
    assert schedules(client)["start"]["status"] == "accepted"

    state.now = stop
    state.instance = "Running"
    state.uncertain = True
    run_worker()
    run_worker()
    assert state.calls == ["start", "stop"]
    assert schedules(client)["stop"]["status"] == "unknown"


def test_instance_accepts_multiple_windows_and_rejects_same_time_conflicts(setup_scheduler):
    client, state, _ = setup_scheduler
    first_start, first_stop = state.now + 30, state.now + 90
    second_start, second_stop = state.now + 150, state.now + 210
    for start, stop in ((first_start, first_stop), (second_start, second_stop)):
        assert client.post(ROOT, json={"instance_id": "gpu", "start_at": at(start),
                                      "stop_at": at(stop)}).status_code == 201
    assert client.post(ROOT, json={"instance_id": "gpu", "start_at": at(first_stop),
                                  "stop_at": at(second_stop + 30)}).status_code == 409
    rows = client.get(ROOT, params={"instance_id": "gpu"}).json()["data"]
    assert [row["scheduled_at"] for row in rows] == [first_start, first_stop, second_start, second_stop]
    assert client.delete(f"{ROOT}/{rows[-1]['id']}").status_code == 200

    for moment, instance_state in ((first_start, "Stopped"), (first_stop, "Running"),
                                  (second_start, "Stopped"), (second_stop, "Running")):
        state.now = moment
        state.instance = instance_state
        run_worker()
    assert state.calls == ["start", "stop", "start"]
    results = {row["id"]: row["status"] for row in client.get(ROOT, params={"instance_id": "gpu"}).json()["data"]}
    assert [results[row["id"]] for row in rows] == ["accepted", "accepted", "accepted", "cancelled"]


def test_cancelled_missed_and_interrupted_plans_do_not_send_requests(setup_scheduler):
    client, state, engine = setup_scheduler
    start, stop = state.now + 30, state.now + 120
    assert client.post(ROOT, json={"instance_id": "gpu", "start_at": at(start), "stop_at": at(stop)}).status_code == 201
    assert client.delete(f"{ROOT}/{schedules(client)['stop']['id']}").status_code == 200
    with Session(engine) as session:
        session.add(ComputePowerSchedule(id="interrupted", connection_id="conn", instance_id="other",
                    action="start", scheduled_at=state.now, deadline_at=state.now + 300,
                    status="running", started_at=state.now))
        session.commit()
    state.now = stop
    run_worker()
    rows = schedules(client)
    assert rows["start"]["status"] == "missed"
    assert rows["stop"]["status"] == "cancelled"
    state.now += 300
    run_worker()
    with Session(engine) as session:
        assert session.get(ComputePowerSchedule, "interrupted").status == "unknown"
    assert not state.calls


def test_schedule_validates_times_spot_instances_and_target_state(setup_scheduler):
    client, state, _ = setup_scheduler
    future = at(state.now + 30)
    for invalid in ({}, {"start_at": at(state.now)}, {"start_at": future, "stop_at": future},
                    {"start_at": future.removesuffix("+00:00")}):
        assert client.post(ROOT, json={"instance_id": "gpu", **invalid}).status_code == 422
    state.spot = True
    assert client.post(ROOT, json={"instance_id": "gpu", "stop_at": future}).status_code == 409
    assert client.post(ROOT, json={"instance_id": "gpu", "start_at": future}).status_code == 201
    state.now += 30
    state.instance = "Running"
    run_worker()
    assert schedules(client)["start"]["status"] == "skipped"
    assert not state.calls
