"""Regression tests for the offline Web chat reset against a temporary mongod."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy/docker"))
pymongo = pytest.importorskip("pymongo")
reset_web_chat = importlib.import_module("reset_web_chat")

TENANT = "enterprise-test"
OTHER_TENANT = "another-enterprise"


def _mongod_binary() -> Path | None:
    configured = os.environ.get("MOVO_TEST_MONGOD")
    candidate = Path(configured).expanduser() if configured else None
    if candidate is None:
        found = shutil.which("mongod")
        candidate = Path(found) if found else None
    if candidate is not None and candidate.is_file() and os.access(candidate, os.X_OK):
        return candidate
    if configured:
        pytest.fail("MOVO_TEST_MONGOD must point to an executable mongod binary")
    return None


@pytest.fixture(scope="session")
def local_mongo():
    binary = _mongod_binary()
    if binary is None:
        pytest.skip("mongod unavailable; set MOVO_TEST_MONGOD to a temporary-test binary")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    temporary = tempfile.TemporaryDirectory(prefix="movo-reset-test-")
    directory = Path(temporary.name)
    data_path = directory / "data"
    data_path.mkdir()
    log_path = directory / "mongod.log"
    process = subprocess.Popen(
        [
            str(binary), "--dbpath", str(data_path), "--bind_ip", "127.0.0.1",
            "--port", str(port), "--nounixsocket", "--logpath", str(log_path),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={key: value for key, value in os.environ.items()
             if key not in {"MONGODB_URI", "MONGODB_DB"}},
    )
    client = pymongo.MongoClient(
        f"mongodb://127.0.0.1:{port}/?directConnection=true",
        serverSelectionTimeoutMS=250,
        connectTimeoutMS=250,
    )
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                log = log_path.read_text(errors="replace") if log_path.exists() else ""
                pytest.fail(f"temporary mongod exited during startup: {log[-3000:]}")
            try:
                client.admin.command("ping")
                break
            except pymongo.errors.PyMongoError:
                time.sleep(0.1)
        else:
            log = log_path.read_text(errors="replace") if log_path.exists() else ""
            pytest.fail(f"temporary mongod did not become ready: {log[-3000:]}")
        yield client
    finally:
        client.close()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        temporary.cleanup()


@pytest.fixture
def db(local_mongo):
    name = f"movo_reset_test_{uuid.uuid4().hex}"
    database = local_mongo[name]
    database.system_bootstrap.insert_one(
        {"_id": "singleton", "completed": True, "main_id": TENANT}
    )
    try:
        yield database
    finally:
        local_mongo.drop_database(name)


def _insert_session(database, session_id, tenant=TENANT, **fields):
    database.chat_sessions.insert_one({"_id": session_id, "main_id": tenant, **fields})


def _insert_target_records(database, session_id, tenant=TENANT, marker="target"):
    """Create both BSON ObjectId and string references in every target collection."""
    for name, field, key in reset_web_chat.TARGETS:
        if key == "_id":
            # The chat session root is created by _insert_session above.
            continue
        for reference in (session_id, str(session_id)):
            document = {field: tenant, key: reference, "marker": marker}
            if name == "agent_kernel_bindings":
                document.update(execution_location="server", preset_id="agent", device_id="")
            database[name].insert_one(document)


def _assert_target_records_exist(database, session_id, tenant=TENANT):
    for name, query in reset_web_chat.filters(tenant, [session_id]):
        assert database[name].count_documents(query) > 0, name


def _assert_target_records_absent(database, session_id, tenant=TENANT):
    for name, query in reset_web_chat.filters(tenant, [session_id]):
        assert database[name].count_documents(query) == 0, name


def test_default_preview_is_read_only(db):
    session_id = reset_web_chat.ObjectId()
    _insert_session(db, session_id)
    _insert_target_records(db, session_id)

    before = {name: db[name].count_documents({}) for name, _, _ in reset_web_chat.TARGETS}
    preview = reset_web_chat.reset(db, TENANT)

    assert preview["state"] == "preview"
    assert preview["counts"] == before
    assert db[reset_web_chat.RECEIPTS].count_documents({}) == 0
    _assert_target_records_exist(db, session_id)


def test_wrong_tenant_and_wrong_plan_are_refused_without_writes(db):
    session_id = reset_web_chat.ObjectId()
    _insert_session(db, session_id)

    with pytest.raises(reset_web_chat.Refused, match="does not match this initialized database"):
        reset_web_chat.reset(db, OTHER_TENANT)
    preview = reset_web_chat.reset(db, TENANT)
    with pytest.raises(reset_web_chat.Refused, match="Preview does not match"):
        reset_web_chat.reset(
            db, TENANT, apply="0" * 64, writers_stopped=True, backup_verified=True
        )

    assert db[reset_web_chat.RECEIPTS].count_documents({}) == 0
    assert db.chat_sessions.find_one({"_id": session_id, "main_id": TENANT})
    assert preview["state"] == "preview"


def test_active_chat_and_fixed_or_queued_work_block_reset(db):
    session_id = reset_web_chat.ObjectId()
    _insert_session(db, session_id, active_run="running", pending_approval_count=0)
    db.agent_kernel_bindings.insert_one({
        "tenant_id": TENANT, "conversation_id": str(session_id),
        "execution_location": "server", "preset_id": "agent", "device_id": "",
        "active_turn": {"claim_state": "running"},
    })
    db.scheduled_jobs.insert_one({
        "main_id": TENANT, "session_id": str(session_id), "enabled": True,
        "session_mode": "fixed",
    })
    db.runtime_suspensions.insert_one({
        "task_id": str(session_id), "status": "suspended",
    })
    db.scheduled_job_runs.insert_one({"main_id": TENANT, "status": "queued"})

    preview = reset_web_chat.reset(db, TENANT)
    assert preview["state"] == "blocked"
    assert preview["blockers"] == {
        "active_or_pending_chats": 1,
        "active_bindings": 1,
        "enabled_fixed_jobs": 1,
        "open_suspensions": 1,
        "unfinished_scheduled_runs": 1,
    }
    with pytest.raises(reset_web_chat.Refused, match="Unresolved chat or scheduled work"):
        reset_web_chat.reset(
            db, TENANT, apply=preview["plan"], writers_stopped=True, backup_verified=True
        )
    assert db[reset_web_chat.RECEIPTS].count_documents({}) == 0


def test_apply_cleans_all_targets_and_preserves_business_login_other_and_desktop_data(db):
    web_id = reset_web_chat.ObjectId()
    desktop_id = reset_web_chat.ObjectId()
    snapshot_id = reset_web_chat.ObjectId()
    other_id = reset_web_chat.ObjectId()
    _insert_session(db, web_id)
    _insert_target_records(db, web_id, marker="web")
    _insert_session(db, desktop_id, execution_location="desktop")
    _insert_target_records(db, desktop_id, marker="desktop")
    _insert_session(db, snapshot_id, execution_location="server")
    _insert_target_records(db, snapshot_id, marker="snapshot")
    db.session_history_snapshots.insert_one(
        {"main_id": TENANT, "session_id": str(snapshot_id), "snapshot": "keep"}
    )
    _insert_session(db, other_id, tenant=OTHER_TENANT)
    _insert_target_records(db, other_id, tenant=OTHER_TENANT, marker="other")
    db.business_orders.insert_one({"main_id": TENANT, "value": "keep"})
    db.users.insert_one({"main_id": TENANT, "email": "keep@example.invalid"})
    db.login_sessions.insert_one({"main_id": TENANT, "token": "keep"})

    preview = reset_web_chat.reset(db, TENANT)
    assert preview["state"] == "preview"
    assert preview["protected_chats"] == 2
    result = reset_web_chat.reset(
        db, TENANT, apply=preview["plan"], writers_stopped=True, backup_verified=True
    )

    assert result == {"state": "complete", "removed_this_run": preview["counts"]}
    _assert_target_records_absent(db, web_id)
    for protected_id, marker in ((desktop_id, "desktop"), (snapshot_id, "snapshot")):
        for name, query in reset_web_chat.filters(TENANT, [protected_id]):
            assert db[name].count_documents(query) > 0, (name, marker)
    _assert_target_records_exist(db, other_id, tenant=OTHER_TENANT)
    assert db.business_orders.find_one({"main_id": TENANT, "value": "keep"})
    assert db.users.find_one({"main_id": TENANT, "email": "keep@example.invalid"})
    assert db.login_sessions.find_one({"main_id": TENANT, "token": "keep"})

    new_id = reset_web_chat.ObjectId()
    _insert_session(db, new_id)
    db.chat_messages.insert_one({"main_id": TENANT, "session_id": str(new_id), "marker": "new"})
    again = reset_web_chat.reset(db, TENANT)
    assert again["state"] == "already_complete"
    assert db.chat_sessions.find_one({"_id": new_id, "main_id": TENANT})
    assert db.chat_messages.find_one({"main_id": TENANT, "session_id": str(new_id)})


def test_resume_uses_only_frozen_ids_after_interruption(db):
    planned_id = reset_web_chat.ObjectId()
    _insert_session(db, planned_id)
    _insert_target_records(db, planned_id)
    preview = reset_web_chat.reset(db, TENANT)
    db[reset_web_chat.RECEIPTS].insert_one({
        "_id": TENANT,
        "state": "started",
        "plan": preview["plan"],
        "ids": [planned_id],
        "counts": preview["counts"],
    })
    # Simulate interruption after deleting the root but before its dependents.
    db.chat_sessions.delete_one({"_id": planned_id, "main_id": TENANT})

    created_after_interruption = reset_web_chat.ObjectId()
    _insert_session(db, created_after_interruption)
    db.chat_messages.insert_one({
        "main_id": TENANT, "session_id": str(created_after_interruption), "marker": "new"
    })

    result = reset_web_chat.reset(
        db, TENANT, resume=preview["plan"], writers_stopped=True, backup_verified=True
    )

    assert result["state"] == "complete"
    _assert_target_records_absent(db, planned_id)
    assert db.chat_sessions.find_one({"_id": created_after_interruption, "main_id": TENANT})
    assert db.chat_messages.find_one({
        "main_id": TENANT, "session_id": str(created_after_interruption), "marker": "new"
    })


def test_deployment_wrapper_through_real_entrypoint_and_cli(db, tmp_path):
    # Replace only Docker. The real entrypoint and the Python sent on stdin run
    # as subprocesses against the disposable database, with no site secrets.
    docker = tmp_path / "docker"
    docker.write_text("""#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$@" > "$CAPTURE"
while [[ "$1" != chat-api ]]; do shift; done
shift
[[ "$1" == python && "$2" == - ]]
shift
exec bash "$ENTRYPOINT" "$PYTHON_BIN" "$@"
""")
    docker.chmod(0o755)
    host, port = db.client.address
    capture = tmp_path / "compose-args"
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "PYTHON_BIN": sys.executable,
        "CAPTURE": str(capture),
        "ENTRYPOINT": str(ROOT / "services/chat-api/entrypoint.sh"),
        "ASKAI_RUNTIME_SECRETS_FILE": str(tmp_path / "no-secrets"),
        "AUTO_INSTALL_SYSTEM_DEPS_ON_START": "false",
        "AUTO_INSTALL_PLAYWRIGHT_ON_START": "false",
        "MONGODB_URI": f"mongodb://{host}:{port}/?directConnection=true",
        "MONGODB_DB": db.name,
    }
    site = ["--env-file", "a site.env", "-p", "lab", "-f", "docker-compose.yml",
            "-f", "deploy/docker/compose.shared-runtime.yml"]
    scope = ["--database", db.name, "--main-id", TENANT]

    def launch(*args, target=scope, compose=site):
        return subprocess.run(
            ["bash", str(ROOT / "deploy/docker/reset-web-chat.sh"), *target, *args, "--", *compose],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20,
        )

    for invalid in ([], ["-p", "test"], ["-f"], ["-f", "-"], [*site, "down", "-v"]):
        assert launch(compose=invalid).returncode == 2
        assert not capture.exists()
    old = reset_web_chat.ObjectId()
    _insert_session(db, old)
    wrong = launch(target=["--database", "admin", "--main-id", TENANT])
    assert wrong.returncode != 0 and "unexpected database" in wrong.stderr
    assert env["MONGODB_URI"] not in wrong.stderr

    preview = launch()
    assert preview.returncode == 0, preview.stderr
    assert capture.read_text().splitlines() == [
        "compose", *site, "run", "--rm", "--no-deps", "--pull", "never", "-T",
        "-e", "AUTO_INSTALL_SYSTEM_DEPS_ON_START=false",
        "-e", "AUTO_INSTALL_PLAYWRIGHT_ON_START=false", "chat-api", "python", "-", *scope,
    ]
    plan = json.loads(preview.stdout.splitlines()[-1])["plan"]
    for ack in ([], ["--writers-stopped"], ["--backup-verified"]):
        assert launch("--apply", plan, *ack).returncode != 0
    assert not db[reset_web_chat.RECEIPTS].find_one({})
    assert db.chat_sessions.find_one({"_id": old})

    action = ["--apply", plan, "--writers-stopped", "--backup-verified"]
    result = launch(*action)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])["state"] == "complete"
    assert not db.chat_sessions.find_one({"_id": old})
    fresh = reset_web_chat.ObjectId()
    _insert_session(db, fresh)
    assert json.loads(launch(*action).stdout.splitlines()[-1])["state"] == "already_complete"
    assert db.chat_sessions.find_one({"_id": fresh})


def test_stale_preview_and_multibatch_protection(db, monkeypatch):
    monkeypatch.setattr(reset_web_chat, "BATCH", 1)
    web, other_web, code, device = [reset_web_chat.ObjectId() for _ in range(4)]
    for oid in (web, other_web, code, device):
        _insert_session(db, oid)
    db.agent_kernel_bindings.insert_many([
        {"tenant_id": TENANT, "conversation_id": str(code), "preset_id": "code"},
        {"tenant_id": TENANT, "conversation_id": str(device), "device_id": "remote-test"},
    ])
    db.chat_uploads.insert_one({"main_id": TENANT, "session_id": str(web)})
    db.scheduled_jobs.insert_one({"main_id": TENANT, "session_id": str(web), "enabled": False})
    preview = reset_web_chat.reset(db, TENANT)
    assert preview["protected_chats"] == 2
    db.chat_sessions.update_one({"_id": web}, {"$set": {"message_count": 4}})
    ack = dict(writers_stopped=True, backup_verified=True)
    with pytest.raises(reset_web_chat.Refused, match="Preview does not match"):
        reset_web_chat.reset(db, TENANT, apply=preview["plan"], **ack)
    assert db.chat_sessions.count_documents({}) == 4
    assert not db[reset_web_chat.RECEIPTS].find_one({})
    preview = reset_web_chat.reset(db, TENANT)
    reset_web_chat.reset(db, TENANT, apply=preview["plan"], **ack)
    assert {r["_id"] for r in db.chat_sessions.find({})} == {code, device}
    assert db.chat_uploads.find_one({"session_id": str(web)})
    assert db.scheduled_jobs.find_one({"session_id": str(web)})


def test_interrupt_between_batches_and_refuse_resume_if_old_chat_grew(db, monkeypatch):
    monkeypatch.setattr(reset_web_chat, "BATCH", 1)
    first, second = reset_web_chat.ObjectId(), reset_web_chat.ObjectId()
    for oid in (first, second):
        _insert_session(db, oid)
        _insert_target_records(db, oid)
    plan = reset_web_chat.reset(db, TENANT)["plan"]
    ack = dict(writers_stopped=True, backup_verified=True)
    collection = type(db.chat_sessions)
    real_delete = collection.delete_many

    def interrupt_after_first_root(self, query):
        result = real_delete(self, query)
        if self.name == "chat_sessions":
            raise OSError("simulated loss of connection")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(collection, "delete_many", interrupt_after_first_root)
        with pytest.raises(OSError, match="simulated"):
            reset_web_chat.reset(db, TENANT, apply=plan, **ack)
    _assert_target_records_absent(db, first)
    _assert_target_records_exist(db, second)
    assert reset_web_chat.reset(db, TENANT)["state"] == "interrupted_or_running"
    with pytest.raises(reset_web_chat.Refused, match="already started"):
        reset_web_chat.reset(db, TENANT, apply=plan, **ack)
    db.chat_messages.insert_many([
        {"main_id": TENANT, "session_id": second, "marker": "late"} for _ in range(3)
    ])
    with pytest.raises(reset_web_chat.Refused, match="grew"):
        reset_web_chat.reset(db, TENANT, resume=plan, **ack)
    assert db.chat_messages.count_documents({"marker": "late"}) == 3
    db.chat_messages.delete_many({"marker": "late"})
    assert reset_web_chat.reset(db, TENANT, resume=plan, **ack)["state"] == "complete"
    _assert_target_records_absent(db, second)
    assert "ids" not in db[reset_web_chat.RECEIPTS].find_one({"_id": TENANT})
