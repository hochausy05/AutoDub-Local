from __future__ import annotations

from array import array
from contextlib import closing
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
import wave

from app.database import Database, SCHEMA_VERSION, utc_now
from app.main import create_app
from app.jobs import JobConflict, JobService
from app.recovery import StartupRecovery
from app.tts import TTSError, TTSService, TTSWorker
from app.translation_revisions import TranslationRevisionService
from app.vieneu_runtime import VieNeuRuntime, batch_outputs


class FixtureRuntimeFactory:
    def __init__(self):
        self.batches = []
        self.options = []
        self.closed = 0
        self.fail_text = None
        self.before_batch = None

    def __call__(self, scratch, cancelled):
        owner = self

        class Runtime:
            inference_calls = 0
            peak_torch_bytes = 0

            def __init__(self):
                self.scratch = scratch

            def start(self, mode):
                return {"ready": True, "cuda": True, "voices": [{"id": "Hải Đăng"}, {"id": "Minh Đức"}],
                        "identity": {"model_revision": "synthetic", "sdk": "fixture"}}

            def synthesize(self, texts, voice, batch_size):
                if owner.before_batch:
                    owner.before_batch(len(owner.batches))
                if cancelled():
                    raise TTSError("job_cancelled")
                owner.batches.append(texts)
                owner.options.append((voice, batch_size))
                self.inference_calls += 1
                outputs = []
                for text in texts:
                    if text == owner.fail_text:
                        outputs.append(TTSError("tts_waveform_invalid"))
                        continue
                    path = scratch / f"{uuid.uuid4().hex}.wav"
                    samples = array("h", [1000] * 24 + [-1000] * 24) * (500 + len(text))
                    with wave.open(str(path), "wb") as output:
                        output.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                        output.writeframes(samples.tobytes())
                    outputs.append(path)
                return outputs

            def close(self):
                owner.closed += 1

        return Runtime()


class TTSIntegrationTests(unittest.TestCase):
    """Reuse the established synthetic media/ASR/translation fixture; no provider calls."""

    def setUp(self):
        from importlib import import_module
        fixture = getattr(import_module("tests.test_translation"), "TranslationTests")
        self._translation_fixture = fixture
        fixture.setUp(self)
        if not self.ffmpeg:
            self.skipTest("ffmpeg unavailable")
        self.translation_run_id, _provider = fixture._ready_single_pass_translation(self)
        self.translation_revisions = TranslationRevisionService(self.db)
        self.translation_revisions.accept_original(self.project["id"], self.translation_run_id, None, "tts-fixture-accept-key-01")
        self.runtime = FixtureRuntimeFactory()
        self.tts = TTSService(self.db, self.jobs, self.artifacts, self.translation_revisions, runtime_factory=self.runtime)
        self.tts_worker = TTSWorker(self.tts)

    def tearDown(self):
        self._translation_fixture.tearDown(self)

    def _create(self, key: str, revision_id: str | None = None, **config):
        accepted = self.translation_revisions.editor_state(self.project["id"], self.translation_run_id)["accepted"]
        return self.tts.create_batch(self.project["id"], revision_id or accepted["id"],
            config, key)

    def test_idempotent_batch_creation_returns_persisted_run_identity(self):
        first = self._create("tts-idempotency-key-0001")
        replay = self._create("tts-idempotency-key-0001")
        self.assertEqual(first["run_id"], replay["run_id"])
        self.assertEqual(first["job"]["id"], replay["job"]["id"])

    def test_batch_creation_rollback_keeps_stage_pointer_and_job_rows_unchanged(self):
        snapshot = {"schema_version": 1, "kind": "vieneu_batch", "unit_count": 2, "units_sha256": "a" * 64}
        with closing(self.db.connect()) as connection:
            before_jobs = connection.execute("SELECT COUNT(*) FROM jobs WHERE project_id=? AND kind='vieneu_batch'", (self.project["id"],)).fetchone()[0]
            before_stage = connection.execute("SELECT input_fingerprint,input_generation FROM stage_pointers WHERE project_id=? AND stage='tts'", (self.project["id"],)).fetchone()
        def fail_hook(_connection, _job_id):
            raise RuntimeError("synthetic rollback")
        with self.assertRaisesRegex(RuntimeError, "synthetic rollback"):
            self.jobs.create_job(self.project["id"],"vieneu_batch",snapshot,"tts-atomic-rollback-0001",
                activation_stage="tts",update_stage_input="tts",creation_hook=fail_hook)
        with closing(self.db.connect()) as connection:
            after_jobs = connection.execute("SELECT COUNT(*) FROM jobs WHERE project_id=? AND kind='vieneu_batch'", (self.project["id"],)).fetchone()[0]
            after_stage = connection.execute("SELECT input_fingerprint,input_generation FROM stage_pointers WHERE project_id=? AND stage='tts'", (self.project["id"],)).fetchone()
        self.assertEqual(after_jobs,before_jobs)
        self.assertEqual(tuple(after_stage) if after_stage else None,tuple(before_stage) if before_stage else None)

    def test_verified_unit_audio_and_projected_duration(self):
        created = self._create("tts-verified-key-00001")
        self.assertTrue(self.tts_worker.run_once())
        run = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(run["status"], "READY")
        self.assertEqual(run["progress"]["ready_units"], run["progress"]["total_units"])
        for unit in run["units"]:
            self.assertEqual(unit["status"], "READY")
            self.assertGreater(unit["artifact"]["sample_count"], 0)
            self.assertEqual(unit["artifact"]["sample_rate"], 48000)
            self.assertGreater(unit["artifact"]["duration_us"], 0)
            opened = self.tts.open_audio(self.project["id"], unit["artifact"]["id"])
            opened[0].close()
        reopened = Database(self.db.data_root)
        reopened.initialize()
        from app.artifacts import ArtifactPublicationService
        artifact_service = ArtifactPublicationService(reopened, self.artifacts.validators.copy())
        job_service = JobService(reopened, artifact_service)
        recovered_tts = TTSService(reopened, job_service, artifact_service, TranslationRevisionService(reopened), runtime_factory=self.runtime)
        artifact_report = artifact_service.reconcile_publications()
        self.assertFalse(artifact_report["startup_blocked"], artifact_report)
        StartupRecovery(reopened, job_service, artifact_service).reconcile()
        recovered = recovered_tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(recovered["status"], "READY")
        self.assertEqual(recovered["progress"]["ready_units"], len(run["units"]))

    def test_partial_failure_retries_only_failed_unit(self):
        accepted = self.translation_revisions.editor_state(self.project["id"], self.translation_run_id)["accepted"]
        self.runtime.fail_text = accepted["units"][1]["final_text"]
        created = self._create("tts-retry-key-000001")
        self.tts_worker.run_once()
        partial = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(partial["status"], "PARTIAL")
        self.assertEqual(partial["progress"]["ready_units"], 2)
        self.runtime.fail_text = None
        self.jobs.retry_job(created["job"]["id"], "FAILED", "tts-retry-key-000002")
        self.tts_worker.run_once()
        ready = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(ready["status"], "READY")
        self.assertEqual(self.runtime.batches[-1], [accepted["units"][1]["final_text"]])
        self.assertEqual(ready["units"][0]["artifact_id"], partial["units"][0]["artifact_id"])

    def test_speed_change_uses_same_raw_and_measures_effective_samples(self):
        original = self._create("tts-natural-speed-key-01", speed=1.0)
        self.tts_worker.run_once()
        run = self.tts.get_run(self.project["id"], original["run_id"])
        self.assertEqual(run["status"], "READY", run["job_error_code"])
        calls = len(self.runtime.batches)
        faster = self._create("tts-faster-speed-key-01", speed=1.2)
        self.tts_worker.run_once()
        sped = self.tts.get_run(self.project["id"], faster["run_id"])
        self.assertEqual(sped["status"], "READY")
        self.assertEqual(len(self.runtime.batches), calls)
        self.assertEqual(self.tts.get_settings(self.project["id"])["speed"], 1.2)
        for original_unit, faster_unit in zip(run["units"], sped["units"], strict=True):
            self.assertGreater(original_unit["artifact"]["sample_count"], faster_unit["artifact"]["sample_count"])
            self.assertEqual(faster_unit["artifact"]["duration_us"], faster_unit["artifact"]["sample_count"] * 1_000_000 // 48000)
        with closing(self.db.connect()) as connection:
            self.assertEqual(connection.execute("SELECT count(DISTINCT raw_artifact_id) FROM vieneu_audio_lineage").fetchone()[0], 3)

    def test_cancel_preserves_published_units_and_followup_uses_cache(self):
        created = self._create("tts-cancel-between-key-1", batch_size=1)
        self.runtime.before_batch = lambda index: self.jobs.request_cancel(created["job"]["id"], "tts-cancel-between-key-2") if index == 1 else None
        self.tts_worker.run_once()
        cancelled = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(cancelled["job_status"], "CANCELLED")
        self.assertEqual(cancelled["progress"]["ready_units"], 1)
        self.assertEqual(cancelled["progress"]["cancelled_units"], 2)
        self.assertEqual(self.runtime.closed, 2)  # probe plus owning Job
        self.runtime.before_batch = None
        followup = self._create("tts-cancel-resume-key-1", batch_size=1)
        self.tts_worker.run_once()
        ready = self.tts.get_run(self.project["id"], followup["run_id"])
        self.assertEqual(ready["status"], "READY")
        self.assertEqual(ready["units"][0]["artifact_id"], cancelled["units"][0]["artifact_id"])

    def test_unchanged_units_reuse_artifacts_when_accepted_revision_changes(self):
        initial = self._create("tts-cache-first-key-01")
        self.tts_worker.run_once()
        before_calls = sum(map(len, self.runtime.batches))
        revisions = self.translation_revisions
        editor = revisions.editor_state(self.project["id"], self.translation_run_id)
        accepted = editor["accepted"]
        draft = revisions.create_draft(self.project["id"], accepted["run_id"], accepted["id"])
        changed = revisions.save_draft(self.project["id"], accepted["run_id"], draft["id"], draft["lock_version"],
            [{"unit_id": draft["units"][1]["unit_id"], "text": "Bản dịch mới, vẫn giữ nguyên ý."}], "tts-cache-edit-key-001")
        newer = revisions.accept_draft(self.project["id"], accepted["run_id"], draft["id"], changed["lock_version"], accepted["id"], "tts-cache-accept-key-01")
        second = self._create("tts-cache-second-key-01", newer["id"])
        self.assertIsNone(self.tts.latest_run(self.project["id"]))
        self.assertFalse(self.tts.get_run(self.project["id"], initial["run_id"])["is_active"])
        self.tts_worker.run_once()
        final = self.tts.get_run(self.project["id"], second["run_id"])
        self.assertEqual(final["status"], "READY")
        self.assertEqual(final["progress"]["reused_units"], 2)
        self.assertEqual(sum(map(len, self.runtime.batches)) - before_calls, 1)
        self.assertTrue(all(unit["status"] == "READY" for unit in final["units"]))

    def test_upstream_change_during_activation_keeps_tts_historical(self):
        created = self._create("tts-stale-at-activation-01")
        complete_attempt = self.jobs.complete_attempt

        def race(*args, **kwargs):
            self.jobs.set_stage_input(self.project["id"], "translation", {"schema_version": 1, "changed": True})
            return complete_attempt(*args, **kwargs)

        with patch.object(self.jobs, "complete_attempt", side_effect=race):
            self.assertTrue(self.tts_worker.run_once())
        run = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(run["status"], "STALE")
        self.assertFalse(run["is_active"])
        self.assertIsNone(self.tts.latest_run(self.project["id"]))
        self.assertEqual(run["progress"]["ready_units"], 3)

    def test_cancel_queued_batch_closes_run_and_units(self):
        created = self._create("tts-queued-cancel-key-01")
        self.jobs.request_cancel(created["job"]["id"], "tts-cancel-request-key-1")
        self.tts.reconcile_cancelled_job(created["job"]["id"])
        run = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(run["status"], "CANCELLED")
        self.assertEqual({unit["status"] for unit in run["units"]}, {"CANCELLED"})

    def test_historical_mp3_playback_and_recovery_retirement(self):
        project_id = self.project["id"]
        legacy_id, unfinished_id, attempt_id = (str(uuid.uuid4()) for _ in range(3))
        fingerprint, stamp = "a" * 64, utc_now()
        with closing(self.db.connect()) as connection:
            for job_id, kind, status in ((legacy_id, "edge_tts_preview", "RUNNING"),
                                         (unfinished_id, "edge_tts_batch", "RUNNING")):
                connection.execute("""INSERT INTO jobs
                    (id,project_id,kind,input_snapshot,input_fingerprint,idempotency_key,request_digest,status,created_at,updated_at)
                    VALUES(?,?,?,'{"schema_version":1}',?,?,?,?,?,?)""",
                    (job_id, project_id, kind, fingerprint, job_id, fingerprint, status, stamp, stamp))
            connection.execute("""INSERT INTO job_attempts
                (id,job_id,attempt_no,status,started_at) VALUES(?,?,1,'RUNNING',?)""",
                (attempt_id, legacy_id, stamp))
        mp3 = self.root / "historical.mp3"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
            "sine=frequency=550:sample_rate=24000", "-t", "0.25", "-ac", "1",
            str(mp3)], check=True, timeout=20)
        artifact = self.artifacts.publish(project_id=project_id, job_id=legacy_id, attempt_id=attempt_id,
            kind="tts_preview", input_fingerprint=fingerprint, fingerprint_version=1, source=mp3.read_bytes())
        with closing(self.db.connect()) as connection:
            connection.execute("""INSERT INTO tts_preview_cache
                (fingerprint,project_id,artifact_id,text_sha256,created_at,last_used_at) VALUES(?,?,?,?,?,?)""",
                (fingerprint, project_id, artifact["id"], fingerprint, stamp, stamp))
        self.jobs.complete_attempt(legacy_id, attempt_id, self.artifacts.completion_evidence(
            legacy_id, attempt_id, [artifact["id"]]))
        StartupRecovery(self.db, self.jobs, self.artifacts).reconcile()
        self.assertEqual(self.jobs.get_job(unfinished_id)["status"], "CANCELLED")
        with self.assertRaisesRegex(JobConflict, "tts_provider_retired"):
            self.jobs.retry_job(unfinished_id, "FAILED", "tts-retired-retry-key-1")
        with self.assertRaisesRegex(JobConflict, "tts_provider_retired"):
            self.jobs.create_job(project_id, "edge_tts_batch", {"schema_version": 1}, "tts-retired-create-key-1")
        self.assertIsNone(self.jobs.claim_next_job("edge_tts_batch"))
        self.tts.runtime_factory = VieNeuRuntime
        with patch.dict("os.environ", {"AUTODUB_VIENEU_PYTHON": ""}):
            self.assertFalse(self.tts.engine_status(refresh=True)["ready"])
            handle, _, _, mime = self.tts.open_audio(project_id, artifact["id"])
            handle.close()
        self.assertEqual(mime, "audio/mpeg")
        self.assertEqual(self.jobs.get_job(legacy_id)["status"], "READY")
        from fastapi.testclient import TestClient

        app = create_app("synthetic-mp3-bootstrap", data_root=self.db.data_root)
        headers = {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-origin"}
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as client:
            boot = client.post("/api/v1/session/bootstrap", json={},
                headers={**headers, "X-Local-Bootstrap": "synthetic-mp3-bootstrap"})
            self.assertEqual(boot.status_code, 200)
            response = client.get(f"/api/v1/projects/{project_id}/tts/artifacts/{artifact['id']}/audio",
                                  headers={**headers, "Range": "bytes=0-31"})
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.headers["Content-Type"], "audio/mpeg")
            self.assertEqual(response.content, mp3.read_bytes()[:32])

    def test_recovery_interrupts_call_and_requeues_only_running_tts_unit(self):
        created = self._create("tts-recovery-key-00001")
        claimed = self.jobs.claim_next_job(kind="vieneu_batch")
        self.assertEqual(claimed["id"], created["job"]["id"])
        attempt_id = claimed["attempt"]["id"]
        with closing(self.db.connect()) as connection:
            unit = connection.execute("SELECT unit_id FROM tts_run_units WHERE tts_run_id=? ORDER BY position LIMIT 1", (created["run_id"],)).fetchone()
            connection.execute("UPDATE tts_run_units SET status='RUNNING' WHERE tts_run_id=? AND unit_id=?", (created["run_id"], unit["unit_id"]))
            connection.execute("INSERT INTO tts_provider_calls(id,project_id,tts_run_id,unit_id,job_attempt_id,call_kind,round_no,call_no,status,started_at) VALUES(?,?,?,?,?,'batch_unit',1,1,'RUNNING',?)", (str(uuid.uuid4()),self.project["id"],created["run_id"],unit["unit_id"],attempt_id,"2026-01-01T00:00:00Z"))
        StartupRecovery(self.db, self.jobs, self.artifacts).reconcile()
        with closing(self.db.connect()) as connection:
            unit_status = connection.execute("SELECT status,retryable FROM tts_run_units WHERE tts_run_id=? AND unit_id=?", (created["run_id"],unit["unit_id"])).fetchone()
            call_status = connection.execute("SELECT status,error_code FROM tts_provider_calls WHERE job_attempt_id=?", (attempt_id,)).fetchone()
        self.assertEqual((unit_status["status"],unit_status["retryable"]), ("QUEUED",1))
        self.assertEqual((call_status["status"],call_status["error_code"]), ("INTERRUPTED","process_interrupted"))

    def test_recovery_honors_vieneu_cancellation(self):
        created = self._create("tts-recovery-cancel-key-01")
        claimed = self.jobs.claim_next_job("vieneu_batch")
        self.jobs.request_cancel(claimed["id"], "tts-recovery-cancel-key-02")
        StartupRecovery(self.db, self.jobs, self.artifacts).reconcile()
        run = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(run["job_status"], "CANCELLED")
        self.assertEqual(run["status"], "CANCELLED")
        self.assertEqual(run["progress"]["cancelled_units"], len(run["units"]))

    def test_preview_is_separate_verified_cached_artifact(self):
        config = {"voice": "Hải Đăng", "speed": 1.2}
        created = self.tts.create_preview(self.project["id"], "Câu nghe thử tổng hợp.", config, "tts-preview-key-00001")
        self.assertTrue(self.tts_worker.run_once())
        result = self.tts.preview_result(self.project["id"], created["job"]["id"])
        self.assertEqual(result["job"]["status"], "READY")
        self.assertIsNotNone(result["artifact_id"])
        stream = self.tts.open_audio(self.project["id"], result["artifact_id"])
        stream[0].close()
        self.assertEqual(self.runtime.options[-1], ("Hải Đăng", 16))
        with closing(self.db.connect()) as connection:
            link = connection.execute("SELECT raw_artifact_id,speed FROM vieneu_audio_lineage WHERE artifact_id=?",
                                      (result["artifact_id"],)).fetchone()
        raw = self.artifacts.verify_ready(link["raw_artifact_id"], self.project["id"])
        effective = self.artifacts.verify_ready(result["artifact_id"], self.project["id"])
        self.assertEqual(link["speed"], 1.2)
        self.assertGreater(raw["verification_metadata"]["sample_count"],
                           effective["verification_metadata"]["sample_count"])
        cached = self.tts.create_preview(self.project["id"], "Câu nghe thử tổng hợp.", config, "tts-preview-key-00002")
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["artifact_id"], result["artifact_id"])

    def test_session_csrf_protection_and_http_range_playback(self):
        from fastapi.testclient import TestClient
        accepted = self.translation_revisions.editor_state(self.project["id"], self.translation_run_id)["accepted"]
        app = create_app("synthetic-bootstrap", data_root=self.db.data_root)
        app.state.tts_service.runtime_factory = self.runtime
        origin = "http://127.0.0.1:5173"
        base_headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin"}
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as client:
            no_session = client.get("/api/v1/providers/vieneu/status", headers=base_headers)
            self.assertEqual(no_session.status_code, 401)
            boot = client.post("/api/v1/session/bootstrap", headers={**base_headers, "Content-Type": "application/json", "X-Local-Bootstrap": "synthetic-bootstrap"}, json={})
            self.assertEqual(boot.status_code, 200)
            csrf = boot.json()["csrf_token"]
            payload = {"translation_revision_id": accepted["id"], "voice": "Hải Đăng"}
            denied = client.post(f"/api/v1/projects/{self.project['id']}/tts/jobs", headers={**base_headers, "Content-Type": "application/json", "Idempotency-Key": "tts-api-no-csrf-0001"}, json=payload)
            self.assertEqual(denied.status_code, 403)
            valid = client.post(f"/api/v1/projects/{self.project['id']}/tts/jobs", headers={**base_headers, "Content-Type": "application/json", "X-CSRF-Token": csrf, "Idempotency-Key": "tts-api-valid-key-001"}, json=payload)
            self.assertEqual(valid.status_code, 202, valid.json().get("error"))
            run_id = valid.json()["run_id"]
            deadline = time.monotonic() + 15
            body = None
            while time.monotonic() < deadline:
                detail = client.get(f"/api/v1/projects/{self.project['id']}/tts/runs/{run_id}", headers=base_headers)
                self.assertEqual(detail.status_code, 200)
                body = detail.json()
                if body["status"] in {"READY", "FAILED", "PARTIAL"}:
                    break
                time.sleep(0.05)
            self.assertIsNotNone(body)
            if body["status"] != "READY":
                with closing(self.db.connect()) as connection:
                    diagnostics = [dict(row) for row in connection.execute("SELECT call_kind,round_no,call_no,status,error_code,exception_class,http_status FROM tts_provider_calls WHERE tts_run_id=?", (run_id,)).fetchall()]
                self.fail(f"TTS run did not complete: status={body['status']}; safe diagnostics={diagnostics}")
            unit_id = body["units"][0]["unit_id"]
            url = f"/api/v1/projects/{self.project['id']}/tts/runs/{run_id}/units/{unit_id}/audio"
            ranged = client.get(url, headers={**base_headers, "Range": "bytes=0-63"})
            self.assertEqual(ranged.status_code, 206)
            self.assertEqual(len(ranged.content), 64)
            self.assertEqual(ranged.headers["Content-Type"], "audio/wav")
            self.assertTrue(ranged.headers["Content-Range"].startswith("bytes 0-63/"))



class RuntimeContractTests(unittest.TestCase):
    def test_missing_python_is_actionable(self):
        with patch.dict("os.environ", {"AUTODUB_VIENEU_PYTHON": ""}):
            with self.assertRaisesRegex(TTSError, "tts_python_unavailable"):
                VieNeuRuntime(Path("."), lambda: False).start("probe")

    def test_missing_cache_is_actionable(self):
        import sys
        with patch.dict("os.environ", {"AUTODUB_VIENEU_PYTHON": sys.executable, "AUTODUB_VIENEU_CACHE": ""}):
            with self.assertRaisesRegex(TTSError, "tts_model_cache_unavailable"):
                VieNeuRuntime(Path("."), lambda: False).start("probe")

    def test_batch_mapping_rejects_wrong_order_and_counts(self):
        units = [{"id": "1", "text": "Một"}, {"id": "2", "text": "Hai"}]
        outputs = [{"id": "1"}, {"id": "2"}]
        self.assertEqual(batch_outputs({"outputs": outputs}, units), outputs)
        for bad in (outputs[:1], outputs + [{"id": "3"}], outputs[::-1], [None, outputs[1]]):
            with self.subTest(bad=bad), self.assertRaisesRegex(TTSError, "tts_batch_mapping_invalid"):
                batch_outputs({"outputs": bad}, units)

    def test_schema_v18_and_v19_migrate_repeatably(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "data")
            database.initialize(target_version=17)
            database.initialize(target_version=18)
            database.initialize(target_version=26)
            database.initialize()
            database.initialize()
            with closing(database.connect()) as connection:
                version = connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
                unit_columns = {row["name"] for row in connection.execute("PRAGMA table_info(tts_run_units)")}
                artifact_columns = {row["name"] for row in connection.execute("PRAGMA table_info(artifacts)")}
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(version, SCHEMA_VERSION)
            self.assertTrue({"retryable", "synthesis_fingerprint", "source_segment_ids_json"}.issubset(unit_columns))
            self.assertIn("content_fingerprint", artifact_columns)

