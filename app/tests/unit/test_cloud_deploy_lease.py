import json
import subprocess
from dataclasses import asdict
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from deploy import lease as module


def lease_file(tmp_path, **overrides):
    path = tmp_path / "lease.json"
    data = asdict(module.Lease("project", "build", module.lease_url("project"), "42"))
    data.update(overrides)
    path.write_text(json.dumps(data))
    return path


def storage_responses(monkeypatch, *responses):
    storage = Mock(side_effect=[json.dumps(value) for value in responses])
    monkeypatch.setattr(module, "command", storage)
    return storage


@pytest.mark.parametrize(
    "overrides", [{"owner": "different"}, {"project": "different"}]
)
def test_rejects_a_different_build_before_contacting_storage(
    tmp_path, monkeypatch, overrides
):
    storage = Mock()
    monkeypatch.setattr(module, "command", storage)
    with pytest.raises(RuntimeError, match="another build"):
        module.assert_lease("project", "build", lease_file(tmp_path, **overrides))
    storage.assert_not_called()


def test_rejects_replaced_lease_generation(tmp_path, monkeypatch):
    storage = storage_responses(monkeypatch, {"generation": "43"})
    with pytest.raises(RuntimeError, match="ownership changed"):
        module.assert_lease("project", "build", lease_file(tmp_path))
    assert storage.call_count == 1


def test_accepts_only_matching_remote_owner_and_generation(tmp_path, monkeypatch):
    storage = storage_responses(monkeypatch, {"generation": "42"}, {"owner": "build"})
    assert (
        module.assert_lease("project", "build", lease_file(tmp_path)).generation == "42"
    )
    assert storage.call_args.args[0] == ["cat", f"{module.lease_url('project')}#42"]


@pytest.mark.parametrize(
    "overrides", [{"url": "gs://other/lock"}, {"generation": ""}, {"generation": 42}]
)
def test_invalid_receipt_cannot_select_a_storage_object(
    tmp_path, monkeypatch, overrides
):
    storage = Mock()
    monkeypatch.setattr(module, "command", storage)
    with pytest.raises(ValueError):
        module.assert_lease("project", "build", lease_file(tmp_path, **overrides))
    storage.assert_not_called()


class FakeBuilds:
    def __init__(self, states=None, newer=(), active_rollouts=()):
        self.states = {"build": "WORKING", **(states or {})}
        self.newer = list(newer)
        self.rollouts = list(active_rollouts)
        self.region = "region"
        self.finish_time = "2026-01-01T00:00:00Z"

    def active_rollouts(self):
        return self.rollouts.pop(0) if self.rollouts else []

    def describe(self, build_id, region=None):
        if build_id not in self.states:
            return None
        return {
            "id": build_id,
            "status": self.states[build_id],
            "finishTime": self.finish_time,
        }

    def newer_than(self, build):
        assert build["id"] == "build"
        return self.newer


def acquire(path, builds=None, wait_seconds=60):
    return module.acquire_lease(
        "project", "build", path, builds or FakeBuilds(), wait_seconds, 0
    )


def precondition_failed():
    return subprocess.CalledProcessError(1, "gcloud")


def test_acquire_never_adopts_another_builds_replacement(tmp_path, monkeypatch):
    storage = storage_responses(
        monkeypatch, {}, {"generation": "43"}, {"owner": "replacement"}
    )
    path = tmp_path / "receipt.json"
    with pytest.raises(RuntimeError, match="another build"):
        acquire(path)
    assert "--if-generation-match=0" in storage.call_args_list[0].args[0]
    assert not path.exists()


def test_acquire_writes_receipt_only_after_remote_owner_verified(tmp_path, monkeypatch):
    storage_responses(monkeypatch, {}, {"generation": "42"}, {"owner": "build"})
    path = tmp_path / "receipt.json"
    lease = acquire(path)
    assert module.Lease.read(path) == lease


def test_acquire_waits_while_a_running_build_holds_the_lease(tmp_path, monkeypatch):
    storage = Mock(
        side_effect=[
            precondition_failed(),
            '{"generation":"41"}',
            '{"owner":"holder"}',
            "{}",
            '{"generation":"42"}',
            '{"owner":"build"}',
        ]
    )
    monkeypatch.setattr(module, "command", storage)
    path = tmp_path / "receipt.json"
    lease = acquire(path, FakeBuilds({"holder": "WORKING"}))
    assert lease.generation == "42"
    assert not any(call.args[0][0] == "rm" for call in storage.call_args_list)


@pytest.mark.parametrize("holder_state", ["FAILURE", "CANCELLED", "TIMEOUT", None])
def test_acquire_takes_over_a_lease_left_by_a_finished_build(
    tmp_path, monkeypatch, holder_state
):
    storage = Mock(
        side_effect=[
            precondition_failed(),
            '{"generation":"41"}',
            '{"owner":"holder"}',
            "",
            "{}",
            '{"generation":"42"}',
            '{"owner":"build"}',
        ]
    )
    monkeypatch.setattr(module, "command", storage)
    states = {} if holder_state is None else {"holder": holder_state}
    acquire(tmp_path / "receipt.json", FakeBuilds(states))
    assert storage.call_args_list[3].args[0] == [
        "rm",
        module.lease_url("project"),
        "--if-generation-match=41",
    ]


def test_takeover_waits_for_repair_rollouts_to_finish(tmp_path, monkeypatch):
    holder = ['{"generation":"41"}', '{"owner":"holder"}']
    storage = Mock(
        side_effect=[
            precondition_failed(),
            *holder,
            precondition_failed(),
            *holder,
            "",
            "{}",
            '{"generation":"42"}',
            '{"owner":"build"}',
        ]
    )
    monkeypatch.setattr(module, "command", storage)
    builds = FakeBuilds(
        {"holder": "FAILURE"}, active_rollouts=[[{"state": "IN_PROGRESS"}]]
    )
    acquire(tmp_path / "receipt.json", builds)
    removals = [call for call in storage.call_args_list if call.args[0][0] == "rm"]
    assert len(removals) == 1
    assert storage.call_args_list.index(removals[0]) == 6


def test_acquire_gives_up_when_the_holder_keeps_running(tmp_path, monkeypatch):
    storage = Mock(
        side_effect=[precondition_failed(), '{"generation":"41"}', '{"owner":"holder"}']
    )
    monkeypatch.setattr(module, "command", storage)
    path = tmp_path / "receipt.json"
    with pytest.raises(TimeoutError, match="holder"):
        acquire(path, FakeBuilds({"holder": "WORKING"}), wait_seconds=0)
    assert not path.exists()


@pytest.mark.parametrize("newer_state", ["QUEUED", "WORKING", "SUCCESS"])
def test_acquire_defers_to_a_newer_build(tmp_path, monkeypatch, newer_state):
    storage = Mock()
    monkeypatch.setattr(module, "command", storage)
    builds = FakeBuilds(newer=[{"id": "newer", "status": newer_state}])
    with pytest.raises(module.Superseded, match="newer"):
        acquire(tmp_path / "receipt.json", builds)
    storage.assert_not_called()


def test_acquire_ignores_a_newer_build_that_failed(tmp_path, monkeypatch):
    storage_responses(monkeypatch, {}, {"generation": "42"}, {"owner": "build"})
    builds = FakeBuilds(newer=[{"id": "newer", "status": "FAILURE"}])
    assert acquire(tmp_path / "receipt.json", builds).generation == "42"


def test_holder_lookup_errors_never_trigger_takeover(monkeypatch):
    def failing(arguments):
        raise subprocess.CalledProcessError(1, "gcloud", stderr="PERMISSION_DENIED")

    monkeypatch.setattr(module, "gcloud_json", failing)
    with pytest.raises(subprocess.CalledProcessError):
        module.Builds("project", "region").describe("holder")


def test_release_is_generation_conditional_and_removes_receipt(tmp_path, monkeypatch):
    storage = storage_responses(
        monkeypatch, {"generation": "42"}, {"owner": "build"}, {}
    )
    path = lease_file(tmp_path)
    module.release_lease("project", "build", path)
    assert storage.call_args.args[0] == [
        "rm",
        module.lease_url("project"),
        "--if-generation-match=42",
    ]
    assert not path.exists()


def test_failed_conditional_delete_retains_receipt(tmp_path, monkeypatch):
    storage = Mock(
        side_effect=[
            '{"generation":"42"}',
            '{"owner":"build"}',
            subprocess.CalledProcessError(1, "gcloud"),
        ]
    )
    monkeypatch.setattr(module, "command", storage)
    path = lease_file(tmp_path)
    with pytest.raises(subprocess.CalledProcessError):
        module.release_lease("project", "build", path)
    assert path.exists()


def test_takeover_waits_until_a_failed_build_has_been_finished_a_while(
    tmp_path, monkeypatch
):
    storage = Mock(
        side_effect=[precondition_failed(), '{"generation":"41"}', '{"owner":"holder"}']
    )
    monkeypatch.setattr(module, "command", storage)
    builds = FakeBuilds({"holder": "FAILURE"})
    builds.finish_time = datetime.now(timezone.utc).isoformat()
    with pytest.raises(TimeoutError):
        acquire(tmp_path / "receipt.json", builds, wait_seconds=0)


def test_takeover_stops_when_the_stale_lease_cannot_be_deleted(tmp_path, monkeypatch):
    holder = ['{"generation":"41"}', '{"owner":"holder","region":"other"}']
    storage = Mock(
        side_effect=[precondition_failed(), *holder, precondition_failed(), *holder]
    )
    monkeypatch.setattr(module, "command", storage)
    builds = FakeBuilds({"holder": "FAILURE"})
    builds.describe = Mock(wraps=builds.describe)
    with pytest.raises(subprocess.CalledProcessError):
        acquire(tmp_path / "receipt.json", builds)
    builds.describe.assert_any_call("holder", "other")
