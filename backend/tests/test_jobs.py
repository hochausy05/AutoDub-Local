import tempfile
import sqlite3
import unittest
import hashlib
import json
import uuid
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from fastapi.testclient import TestClient

from app.database import Database, IdempotencyConflict, SCHEMA_VERSION
from app.artifacts import ArtifactError, CompletionEvidence
from app.jobs import JobConflict, JobInputError, JobNotFound, JobService, _union_runtime_us
from app.main import create_app


class DurableJobTests(unittest.TestCase):
    class TestValidator:
        version = "test-blob-v1"

        def validate(self, path):
            content = path.read_bytes()
            if not content.startswith(b"ADTEST-v1\n"):
                raise ArtifactError("invalid_test_blob")
            return {"format": "ADTEST-v1", "payload_size": len(content) - 10}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_root = Path(self.temp.name) / "data"
        self.app = create_app("jobs-test-secret", data_root=self.data_root)
        self.client = TestClient(self.app, client=("127.0.0.1", 50100))
        self.client.__enter__()
        self.headers = {
            "host": "127.0.0.1:8000",
            "origin": "http://127.0.0.1:5173",
            "sec-fetch-site": "same-origin",
        }
        bootstrap = self.client.post(
            "/api/v1/session/bootstrap",
            headers={**self.headers, "content-type": "application/json", "x-local-bootstrap": "jobs-test-secret"},
            json={},
        )
        self.assertEqual(bootstrap.status_code, 200)
        self.csrf = bootstrap.json()["csrf_token"]
        project = self.client.post(
            "/api/v1/projects",
            headers={**self.headers, "x-csrf-token": self.csrf, "idempotency-key": "jobs-project-idem-key-01"},
            json={"name": "Job test project"},
        )
        self.assertEqual(project.status_code, 201)
        self.project_id = project.json()["id"]
        self.service: JobService = self.app.state.job_service
        self.artifacts = self.app.state.artifact_service
        self.artifacts.validators["test_blob"] = self.TestValidator()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def create_job(self, key="job-create-idempotency-01", snapshot=None):
        return self.service.create_job(
            self.project_id,
            "test_controlled",
            snapshot or {"schema_version": 1, "test_case": "controlled_lifecycle"},
            key,
        )

    def claim(self, job):
        claimed = self.service.claim_next_job()
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], job["id"])
        return claimed

    def evidence(self, job, claimed):
        artifact = self.artifacts.publish(
            project_id=self.project_id,
            job_id=job["id"],
            attempt_id=claimed["attempt"]["id"],
            kind="test_blob",
            input_fingerprint=job["input_fingerprint"],
            fingerprint_version=1,
            source=b"ADTEST-v1\npayload",
        )
        return self.artifacts.completion_evidence(job["id"], claimed["attempt"]["id"], [artifact["id"]])

    def test_atomic_active_job_group_blocks_concurrent_render_and_preview_and_unlocks_on_terminal(self):
        barrier = Barrier(2)

        def submit(kind: str, key: str):
            barrier.wait(timeout=5)
            return self.service.create_job(self.project_id, kind,
                {"schema_version": 1, "kind": kind}, key,
                active_job_kinds=("video_render", "render_preview"))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, "video_render", "render-race-key-0001"),
                       pool.submit(submit, "render_preview", "preview-race-key-0001")]
            results = []
            conflicts = 0
            for future in futures:
                try:
                    results.append(future.result(timeout=10))
                except JobConflict as exc:
                    self.assertEqual(str(exc), "job_already_active")
                    conflicts += 1
        self.assertEqual(len(results), 1, {"results": results, "conflicts": conflicts})
        self.assertEqual(conflicts, 1)
        winner = results[0]
        replay_kind = winner["kind"]
        replay_key = "render-race-key-0001" if replay_kind == "video_render" else "preview-race-key-0001"
        replay = self.service.create_job(self.project_id, replay_kind,
            {"schema_version": 1, "kind": replay_kind}, replay_key,
            active_job_kinds=("video_render", "render_preview"))
        self.assertEqual(replay["id"], winner["id"])
        claimed = self.service.claim_next_job(kind=winner["kind"])
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], winner["id"])
        self.service.fail_attempt(winner["id"], claimed["attempt"]["id"], "test_guard_terminal", retryable=False)
        unlocked = self.service.create_job(self.project_id,
            "render_preview" if replay_kind == "video_render" else "video_render",
            {"schema_version": 1, "kind": "after-terminal"}, "render-unlock-key-0001",
            active_job_kinds=("video_render", "render_preview"))
        self.assertEqual(unlocked["status"], "QUEUED")

    def test_project_runtime_merges_overlapping_attempts_without_inventing_missing_time(self):
        anchor = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
        seconds = lambda value: anchor.fromtimestamp(anchor.timestamp() + value, timezone.utc)
        self.assertEqual(_union_runtime_us([(seconds(0), seconds(10)), (seconds(5), seconds(12)),
                                            (seconds(20), seconds(25))]), 17_000_000)
        self.assertEqual(_union_runtime_us([]), 0)
        self.assertEqual(_union_runtime_us([(seconds(3), seconds(3))]), 0)

    def test_project_job_history_api_is_session_protected_and_reads_persisted_attempts(self):
        created = self.create_job(key="project-job-history-idem-01")
        response = self.client.get(f"/api/v1/projects/{self.project_id}/jobs", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["id"], created["id"])
        self.assertEqual(payload["items"][0]["status"], "QUEUED")
        self.assertEqual(payload["items"][0]["attempts"], [])
        self.assertNotIn("input_snapshot", payload["items"][0])
        self.assertEqual(payload["limit"], 100)
        self.assertEqual(payload["summary"], {"total": 1, "ended": 0, "active": 1, "failed_or_cancelled": 0, "runtime_us": 0})
        claimed = self.claim(created)
        active = self.client.get(f"/api/v1/projects/{self.project_id}/jobs", headers=self.headers).json()
        self.assertEqual(active["summary"]["active"], 1)
        self.assertGreaterEqual(active["summary"]["runtime_us"], 0)
        self.assertEqual(active["items"][0]["attempt"]["id"], claimed["attempt"]["id"])
        self.client.cookies.clear()
        self.assertEqual(self.client.get(f"/api/v1/projects/{self.project_id}/jobs", headers=self.headers).status_code, 401)

    def test_retry_after_deadline_is_enforced_and_exposed(self):
        job = self.create_job(key="job-retry-after-deadline-01")
        claimed = self.claim(job)
        retry_after_at = "2099-01-01T00:00:00Z"
        failed = self.service.fail_attempt(job["id"], claimed["attempt"]["id"], "temporary_provider_error",
                                           retryable=True, retry_after_at=retry_after_at)
        self.assertFalse(failed["retry_available"])
        self.assertEqual(failed["retry_block_reason"], "retry_cooldown")
        self.assertEqual(failed["attempt"]["retry_after_at"], retry_after_at)
        with self.assertRaisesRegex(JobConflict, "retry_cooldown"):
            self.service.retry_job(job["id"], "FAILED", "job-retry-after-idem-0001")
        with closing(self.app.state.database.connect()) as connection:
            connection.execute("UPDATE job_attempts SET retry_after_at='2000-01-01T00:00:00Z' WHERE id=?", (claimed["attempt"]["id"],))
        ready = self.service.get_job(job["id"])
        self.assertTrue(ready["retry_available"])
        retried = self.service.retry_job(job["id"], "FAILED", "job-retry-after-idem-0002")
        self.assertEqual(retried["status"], "QUEUED")

    def test_migrations_v4_through_v11_preserve_core_01a_b_c_data(self):
        legacy_root = Path(self.temp.name) / "legacy"
        legacy = Database(legacy_root)
        legacy.initialize(target_version=1)
        project, _ = legacy.create_project("Pre-v2 project", "legacy-project-idem-key-01")
        legacy.initialize(target_version=2)
        job_id = str(uuid.uuid4())
        attempt_id = str(uuid.uuid4())
        snapshot = '{"schema_version":1}'
        fingerprint = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
        with closing(legacy.connect()) as connection:
            connection.execute(
                "INSERT INTO jobs(id,project_id,kind,input_snapshot,input_fingerprint,idempotency_key,request_digest,status,cancel_requested,lock_version,created_at,updated_at) VALUES(?,?,?, ?,?,'legacy-job-idem-key-01',?,'RUNNING',0,2,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')",
                (job_id, project["id"], "migration_test", snapshot, fingerprint, fingerprint),
            )
            connection.execute(
                "INSERT INTO job_attempts(id,job_id,attempt_no,status,started_at) VALUES(?,?,1,'RUNNING','2026-01-01T00:00:00Z')",
                (attempt_id, job_id),
            )
        legacy.initialize(target_version=3)
        with closing(legacy.connect()) as connection:
            self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 3)
        legacy.initialize()
        with closing(legacy.connect()) as connection:
            self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM projects WHERE id=?", (project["id"],)).fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM jobs WHERE id=?", (job_id,)).fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM job_attempts WHERE id=?", (attempt_id,)).fetchone()[0], 1)
        legacy.initialize()
        with closing(legacy.connect()) as connection:
            self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION)

    def test_running_job_and_attempt_are_interrupted_on_backend_restart(self):
        job = self.create_job()
        claimed = self.claim(job)
        attempt_id = claimed["attempt"]["id"]
        self.client.__exit__(None, None, None)
        reopened = TestClient(create_app("reopened-jobs-secret", data_root=self.data_root), client=("127.0.0.1", 50101))
        with reopened:
            headers = {**self.headers, "content-type": "application/json", "x-local-bootstrap": "reopened-jobs-secret"}
            self.assertEqual(reopened.post("/api/v1/session/bootstrap", headers=headers, json={}).status_code, 200)
            response = reopened.get(f"/api/v1/jobs/{job['id']}", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "INTERRUPTED")
            self.assertEqual(response.json()["attempt"]["id"], attempt_id)
            self.assertEqual(response.json()["attempt"]["status"], "INTERRUPTED")
            self.assertNotIn("input_snapshot", response.json())

    def test_job_creation_idempotency_replays_same_job_and_conflicts_on_changed_payload(self):
        job = self.create_job()
        with ThreadPoolExecutor(max_workers=2) as pool:
            replays = list(pool.map(lambda _index: self.create_job(snapshot={"test_case": "controlled_lifecycle", "schema_version": 1}), range(2)))
        self.assertEqual([item["id"] for item in replays], [job["id"], job["id"]])
        self.assertEqual(replays[0]["status"], "QUEUED")
        with self.assertRaises(IdempotencyConflict):
            self.create_job(snapshot={"schema_version": 1, "test_case": "different"})
        with closing(self.app.state.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE jobs SET input_snapshot='{}' WHERE id=?", (job["id"],))

    def test_concurrent_claimers_create_one_attempt_for_one_job(self):
        job = self.create_job()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: self.service.claim_next_job(), range(2)))
        claimed = [result for result in results if result is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["id"], job["id"])
        self.assertEqual(len(claimed[0]["attempts"]), 1)
        self.assertEqual(claimed[0]["attempt"]["attempt_no"], 1)
        self.assertIsNone(self.service.claim_next_job())

    def test_cancel_queued_job_without_attempt(self):
        job = self.create_job()
        cancelled = self.service.request_cancel(job["id"], "job-cancel-queued-key-01")
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertTrue(cancelled["cancel_requested"])
        self.assertIsNone(cancelled["attempt"])

    def test_cancel_running_job_waits_for_attempt_stop_and_never_marks_ready(self):
        job = self.create_job()
        claimed = self.claim(job)
        pending = self.service.request_cancel(job["id"], "job-cancel-running-key-01")
        self.assertEqual(pending["status"], "CANCEL_REQUESTED")
        stopped = self.service.complete_attempt(job["id"], claimed["attempt"]["id"], self.evidence(job, claimed))
        self.assertEqual(stopped["status"], "CANCELLED")
        self.assertEqual(stopped["attempt"]["status"], "CANCELLED")

    def test_cancel_completion_race_has_one_transactional_winner(self):
        job = self.create_job()
        claimed = self.claim(job)
        gate = Barrier(2)

        def cancel():
            gate.wait()
            return self.service.request_cancel(job["id"], "job-race-cancel-key-01")

        def complete():
            gate.wait()
            return self.service.complete_attempt(job["id"], claimed["attempt"]["id"], self.evidence(job, claimed))

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_future = pool.submit(cancel)
            complete_future = pool.submit(complete)
            cancel_result = cancel_future.result()
            complete_result = complete_future.result()
        final = self.service.get_job(job["id"])
        self.assertIn(final["status"], {"READY", "CANCELLED"})
        if final["status"] == "READY":
            self.assertEqual(final["attempt"]["status"], "SUCCEEDED")
            self.assertEqual(cancel_result["status"], "READY")
        else:
            self.assertEqual(final["attempt"]["status"], "CANCELLED")
            self.assertNotEqual(complete_result["status"], "READY")

    def test_failure_retry_keeps_attempt_history_and_sanitizes_error(self):
        job = self.create_job()
        first = self.claim(job)
        failed = self.service.fail_attempt(job["id"], first["attempt"]["id"], "C:\\private\\traceback.txt", retryable=True)
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(failed["error_code"], "worker_failed")
        self.assertTrue(failed["attempt"]["retryable"])
        queued = self.service.retry_job(job["id"], "FAILED", "job-retry-idempotency-key-01")
        replay = self.service.retry_job(job["id"], "FAILED", "job-retry-idempotency-key-01")
        self.assertEqual(queued["status"], "QUEUED")
        self.assertEqual(replay["id"], job["id"])
        second = self.claim(queued)
        self.assertEqual(len(second["attempts"]), 2)
        self.assertEqual(second["attempts"][0]["status"], "FAILED")
        self.assertEqual(second["attempts"][0]["error_code"], "worker_failed")
        self.assertEqual(second["attempts"][1]["attempt_no"], 2)

    def test_interrupted_job_can_be_retried_after_reconciliation_state_is_recorded(self):
        job = self.create_job()
        first = self.claim(job)
        stamp = first["attempt"]["started_at"]
        with closing(self.app.state.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE job_attempts SET status='INTERRUPTED',ended_at=?,retryable=1 WHERE id=?",
                (stamp, first["attempt"]["id"]),
            )
            connection.execute(
                "UPDATE jobs SET status='INTERRUPTED',lock_version=lock_version+1,updated_at=? WHERE id=?",
                (stamp, job["id"]),
            )
            connection.commit()
        retried = self.service.retry_job(job["id"], "INTERRUPTED", "job-interrupted-retry-key-01")
        self.assertEqual(retried["status"], "QUEUED")
        second = self.claim(retried)
        self.assertEqual([attempt["status"] for attempt in second["attempts"]], ["INTERRUPTED", "RUNNING"])

    def test_retry_requires_retryable_error_and_stops_at_attempt_limit(self):
        permanent = self.create_job(key="job-permanent-failure-key-01")
        permanent_attempt = self.claim(permanent)
        self.service.fail_attempt(permanent["id"], permanent_attempt["attempt"]["id"], "invalid_input", retryable=False)
        with self.assertRaisesRegex(JobConflict, "job_not_retryable"):
            self.service.retry_job(permanent["id"], "FAILED", "job-permanent-retry-key-01")

        bounded = self.create_job(key="job-retry-cap-create-key-01")
        for attempt_number in range(1, 4):
            claimed = self.claim(bounded)
            self.service.fail_attempt(bounded["id"], claimed["attempt"]["id"], "temporary_error", retryable=True)
            if attempt_number < 3:
                bounded = self.service.retry_job(
                    bounded["id"], "FAILED", f"job-retry-cap-key-{attempt_number:04d}"
                )
        with self.assertRaisesRegex(JobConflict, "retry_limit_reached"):
            self.service.retry_job(bounded["id"], "FAILED", "job-retry-cap-final-key-01")
        self.assertEqual(len(self.service.get_job(bounded["id"])["attempts"]), 3)
        self.assertFalse(self.service.get_job(bounded["id"])["retry_available"])
        self.assertEqual(self.service.get_job(bounded["id"])["retry_block_reason"], "retry_limit_reached")

    def test_job_api_reports_retry_availability_and_limit_to_ui(self):
        job = self.create_job(key="job-api-retry-state-create-01")
        for attempt_no in range(1, 4):
            claimed = self.claim(job)
            self.service.fail_attempt(job["id"], claimed["attempt"]["id"], "temporary_error", retryable=True)
            response = self.client.get(f"/api/v1/jobs/{job['id']}", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            if attempt_no < 3:
                self.assertTrue(response.json()["retry_available"])
                self.assertIsNone(response.json()["retry_block_reason"])
                job = self.service.retry_job(job["id"], "FAILED", f"job-api-retry-state-{attempt_no:02d}")
            else:
                self.assertFalse(response.json()["retry_available"])
                self.assertEqual(response.json()["retry_block_reason"], "retry_limit_reached")

    def test_unverified_completion_and_invalid_transitions_are_rejected(self):
        job = self.create_job()
        with self.assertRaises(JobConflict):
            self.service.retry_job(job["id"], "FAILED", "invalid-retry-key-000001")
        with self.assertRaises(JobNotFound):
            self.service.complete_attempt(job["id"], "00000000-0000-4000-8000-000000000000", object())
        claimed = self.claim(job)
        with self.assertRaises(JobConflict):
            self.service.complete_attempt(job["id"], claimed["attempt"]["id"], object())
        with self.assertRaises(TypeError):
            CompletionEvidence(job["id"], claimed["attempt"]["id"], (), job["input_fingerprint"], _seal=object())
        self.assertEqual(self.service.get_job(job["id"])["status"], "RUNNING")

    def test_progress_is_bounded_and_reported_by_api_service(self):
        job = self.create_job()
        claimed = self.claim(job)
        result = self.service.update_attempt_progress(
            job["id"], claimed["attempt"]["id"], {"phase": "controlled", "completed_units": 1, "total_units": 3, "fraction": 0.33}
        )
        self.assertEqual(result["progress"]["total_units"], 3)
        with self.assertRaisesRegex(JobInputError, "invalid_progress"):
            self.service.update_attempt_progress(job["id"], claimed["attempt"]["id"], {"message": "private text"})

    def test_api_requires_session_csrf_and_hides_project_mismatch(self):
        job = self.create_job()
        session_cookie = self.client.cookies.get("autodub_session")
        self.client.cookies.clear()
        anonymous = self.client.get(f"/api/v1/jobs/{job['id']}", headers=self.headers)
        self.assertEqual(anonymous.status_code, 401)
        denied = self.client.post(
            f"/api/v1/jobs/{job['id']}/cancel",
            headers={**self.headers, "idempotency-key": "job-api-cancel-key-0001"},
            json={},
        )
        self.assertEqual(denied.status_code, 401)
        self.client.cookies.set("autodub_session", session_cookie)
        missing_csrf = self.client.post(
            f"/api/v1/jobs/{job['id']}/cancel",
            headers={**self.headers, "idempotency-key": "job-api-cancel-key-0001"},
            json={},
        )
        self.assertEqual(missing_csrf.status_code, 403)
        other = self.client.post(
            "/api/v1/projects",
            headers={**self.headers, "x-csrf-token": self.csrf, "idempotency-key": "jobs-other-project-key-01"},
            json={"name": "Other project"},
        ).json()["id"]
        mismatch = self.client.get(f"/api/v1/jobs/{job['id']}?project_id={other}", headers=self.headers)
        self.assertEqual(mismatch.status_code, 404)
        self.assertEqual(self.client.post("/api/v1/jobs", headers=self.headers, json={}).status_code, 404)

    def test_job_cancel_and_retry_api_use_idempotency_and_error_envelope(self):
        queued = self.create_job()
        cancel = self.client.post(
            f"/api/v1/jobs/{queued['id']}/cancel",
            headers={**self.headers, "x-csrf-token": self.csrf, "idempotency-key": "job-api-cancel-key-0002"},
            json={},
        )
        self.assertEqual(cancel.status_code, 200)
        self.assertEqual(cancel.json()["status"], "CANCELLED")

        failed_job = self.create_job(key="job-create-for-api-retry-01")
        claimed = self.claim(failed_job)
        self.service.fail_attempt(failed_job["id"], claimed["attempt"]["id"], "provider_unavailable", retryable=True)
        retry_headers = {**self.headers, "x-csrf-token": self.csrf, "idempotency-key": "job-api-retry-idempotency-01"}
        retried = self.client.post(
            f"/api/v1/jobs/{failed_job['id']}/retry",
            headers=retry_headers,
            json={"expected_status": "FAILED"},
        )
        self.assertEqual(retried.status_code, 202)
        self.assertEqual(retried.json()["status"], "QUEUED")
        replay = self.client.post(
            f"/api/v1/jobs/{failed_job['id']}/retry",
            headers=retry_headers,
            json={"expected_status": "FAILED"},
        )
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.json()["id"], failed_job["id"])
        conflict = self.client.post(
            f"/api/v1/jobs/{failed_job['id']}/retry",
            headers={**self.headers, "x-csrf-token": self.csrf, "idempotency-key": "job-api-retry-conflict-01"},
            json={"expected_status": "FAILED"},
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "job_status_conflict")


if __name__ == "__main__":
    unittest.main()
