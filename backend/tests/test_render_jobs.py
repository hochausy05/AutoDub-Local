from __future__ import annotations

import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from fastapi.testclient import TestClient
from unittest.mock import patch

from app.render_core import RenderEngine, RenderError
from app.render_jobs import RenderJobService, RenderMP4Validator, RenderWorker
from app.jobs import JobConflict
from app.render_subtitles import SubtitleRegionEvent, SubtitleRegionPlan
from app.subtitle_review import SubtitlePreparationWorker
from app.main import create_app


class RenderProductionJobIntegrationTests(unittest.TestCase):
    """Runs a synthetic approved Project through durable Job, real FFmpeg and artifact publication."""

    def setUp(self):
        fixture_type = getattr(import_module("tests.test_sync_integration"), "SyncRuntimeIntegrationTests")
        self.fixture = fixture_type
        fixture_type.setUp(self)
        self.engine = RenderEngine(self.ffmpeg, self.ffprobe.executable, timeout_seconds=90)
        self.artifacts.validators["render_mp4"] = RenderMP4Validator(self.ffprobe.executable)
        self.service = RenderJobService(self.db, self.jobs, self.artifacts, self.sync, self.engine)
        self.worker = RenderWorker(self.service)
        self.export_temp = tempfile.TemporaryDirectory()
        qualification_root = os.environ.get("RENDER_01F_QUALIFICATION_OUTPUT")
        self.export_dir = Path(qualification_root).resolve() if qualification_root else Path(self.export_temp.name).resolve()
        self.export_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.export_temp.cleanup()
        self.fixture.tearDown(self)

    def _create_service_job(self, plan_id, filename, key, *, flip=False, mute=False, replace_subtitles=False):
        session_token = "render-test-session"
        selection = self.service._issue_output_selection(self.project["id"], session_token, self.export_dir)
        return self.service.create(self.project["id"], session_token=session_token,
            output_selection_id=selection["selection_id"], sync_plan_id=plan_id, filename=filename,
            horizontal_flip=flip, mute_original_audio=mute, replace_subtitles=replace_subtitles, key=key)

    def test_approved_plan_renders_and_activates_verified_output(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-job-tts-0000001")
        draft, *_ = self.fixture._sync(self, "render-job-sync-0000001")
        approved = self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-job-approve-001")
        readiness = self.service.readiness(self.project["id"])
        self.assertTrue(readiness["ready"])
        job = self._create_service_job(approved["id"], "synthetic-final.mp4", "render-job-create-000001", flip=True)
        self.assertEqual(job["status"], "QUEUED")
        self.assertTrue(self.worker.run_once())
        result = self.jobs.get_job(job["id"], self.project["id"])
        self.assertEqual(result["status"], "READY", result)
        with closing(self.db.connect()) as connection:
            run = connection.execute("SELECT * FROM render_runs WHERE job_id=?", (job["id"],)).fetchone()
            pointer = connection.execute("SELECT active_artifact_id FROM stage_pointers WHERE project_id=? AND stage='render'", (self.project["id"],)).fetchone()
        self.assertIsNotNone(run)
        self.assertEqual(pointer["active_artifact_id"], run["artifact_id"])
        artifact = self.artifacts.verify_ready(run["artifact_id"], self.project["id"])
        self.assertEqual(artifact["kind"], "render_mp4")
        self.assertGreater(run["actual_duration_us"], 0)
        self.assertEqual(run["width"], 96)
        with closing(self.db.connect()) as connection:
            export = connection.execute("SELECT id FROM render_export_records WHERE job_id=? ORDER BY created_at DESC LIMIT 1", (job["id"],)).fetchone()
            connection.execute("UPDATE render_export_records SET status='FAILED',error_code='qualification_injected_copy_failure' WHERE id=?", (export["id"],))
        selection = self.service._issue_output_selection(self.project["id"], "render-test-session", self.export_dir)
        retried = self.service.retry_export(self.project["id"], export["id"], session_token="render-test-session",
            output_selection_id=selection["selection_id"], filename="verified-artifact-retry.mp4", key="render-export-retry-000001")
        self.assertEqual(retried["status"], "EXPORTED", retried)
        self.assertEqual(retried["output_sha256"], artifact["sha256"])
        self.assertTrue((self.export_dir / "verified-artifact-retry.mp4").is_file())
        with closing(self.db.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM render_runs WHERE job_id=?", (job["id"],)).fetchone()[0], 1)

    def test_project_api_directory_selection_real_ffmpeg_and_atomic_named_export(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-api-tts-00000001")
        draft, *_ = self.fixture._sync(self, "render-api-sync-000000001")
        approved = self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-api-approve-00001")
        output_root = os.environ.get("RENDER_01F_QUALIFICATION_OUTPUT")
        output_dir = Path(output_root).resolve() if output_root else Path(self.temp.name) / "exported videos"
        output_dir.mkdir(parents=True, exist_ok=True)
        app = create_app("render-api-smoke-secret", data_root=self.db.data_root)
        client = TestClient(app, client=("127.0.0.1", 50000))
        headers = {"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173", "sec-fetch-site": "same-origin"}
        bootstrap = client.post("/api/v1/session/bootstrap", headers={**headers, "x-local-bootstrap": "render-api-smoke-secret", "content-type": "application/json"}, json={})
        self.assertEqual(bootstrap.status_code, 200)
        csrf = bootstrap.json()["csrf_token"]

        def select_directory(_helper, request):
            return {"nonce": request["nonce"], "cancelled": False, "path": str(output_dir)}

        with patch("app.render_jobs.run_windows_picker", side_effect=select_directory):
            selected = client.post(f"/api/v1/projects/{self.project['id']}/render/output-directory-selections",
                                   headers={**headers, "x-csrf-token": csrf, "content-type": "application/json"}, json={})
        self.assertEqual(selected.status_code, 201, selected.text)
        self.assertEqual(selected.json()["display_path"], str(output_dir))
        request = {"sync_plan_id": approved["id"], "output_directory_selection_id": selected.json()["selection_id"],
                   "filename": "cổng-tải-thử.mp4", "horizontal_flip": True, "mute_original_audio": False,
                   "replace_subtitles": False}
        created = client.post(f"/api/v1/projects/{self.project['id']}/render/jobs",
                              headers={**headers, "x-csrf-token": csrf, "idempotency-key": "render-api-create-0000001", "content-type": "application/json"}, json=request)
        self.assertEqual(created.status_code, 202, created.text)
        app.state.startup_recovery.reconcile()
        self.assertTrue(app.state.render_worker.run_once())
        result = self.jobs.get_job(created.json()["id"], self.project["id"])
        self.assertEqual(result["status"], "READY", result)
        destination = output_dir / request["filename"]
        self.assertTrue(destination.is_file())
        with closing(self.db.connect()) as connection:
            exported = connection.execute("SELECT * FROM render_export_records WHERE job_id=?", (result["id"],)).fetchone()
            run = connection.execute("SELECT * FROM render_runs WHERE job_id=?", (result["id"],)).fetchone()
        self.assertEqual(exported["status"], "EXPORTED")
        self.assertEqual(exported["destination_path"], str(destination))
        self.assertEqual(exported["output_size"], run["output_size"])
        self.assertEqual(run["encoder"], "libx264")
        self.assertEqual(exported["output_sha256"], run["output_sha256"])
        with closing(app.state.database.connect()) as connection:
            connection.execute("UPDATE render_export_records SET status='PENDING',output_sha256=NULL,output_size=NULL,completed_at=NULL WHERE id=?", (exported["id"],))
        recovery = app.state.startup_recovery.reconcile()
        self.assertEqual(recovery["render_exports_recovered"], 1)
        with closing(app.state.database.connect()) as connection:
            recovered_export = connection.execute("SELECT status,output_sha256,output_size FROM render_export_records WHERE id=?", (exported["id"],)).fetchone()
        self.assertEqual(recovered_export["status"], "EXPORTED")
        self.assertEqual(recovered_export["output_sha256"], run["output_sha256"])
        self.assertEqual(hashlib.sha256(destination.read_bytes()).hexdigest(), run["output_sha256"])
        history = client.get(f"/api/v1/projects/{self.project['id']}/render/history", headers=headers)
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()["items"][0]["export_status"], "EXPORTED")
        with patch("app.render_jobs.os.startfile", create=True) as startfile:
            opened = client.post(f"/api/v1/projects/{self.project['id']}/render/exports/{exported['id']}/open",
                                 headers={**headers, "x-csrf-token": csrf, "content-type": "application/json"}, json={})
            folder = client.post(f"/api/v1/projects/{self.project['id']}/render/exports/{exported['id']}/open-folder",
                                 headers={**headers, "x-csrf-token": csrf, "content-type": "application/json"}, json={})
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(folder.status_code, 200, folder.text)
        self.assertEqual(startfile.call_args_list[0].args[0], str(destination))
        self.assertEqual(startfile.call_args_list[1].args[0], str(output_dir))
        replay = client.post(f"/api/v1/projects/{self.project['id']}/render/jobs",
                             headers={**headers, "x-csrf-token": csrf, "idempotency-key": "render-api-create-0000001", "content-type": "application/json"}, json=request)
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertEqual(replay.json()["id"], created.json()["id"])
        duplicate = client.post(f"/api/v1/projects/{self.project['id']}/render/jobs",
                                headers={**headers, "x-csrf-token": csrf, "idempotency-key": "render-api-create-0000002", "content-type": "application/json"}, json=request)
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "render_output_selection_claimed")

    def test_draft_plan_is_blocked_and_subtitle_without_review_is_rejected(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-job-tts-reject-001")
        draft, *_ = self.fixture._sync(self, "render-job-sync-reject-001")
        self.assertFalse(self.service.readiness(self.project["id"])["ready"])
        with self.assertRaisesRegex(RenderError, "not_active_approved"):
            self._create_service_job(draft["id"], "blocked.mp4", "render-job-draft-000001")
        approved = self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-job-approve-no-subtitle-001")
        with self.assertRaisesRegex(RenderError, "subtitle_review_missing"):
            self._create_service_job(approved["id"], "blocked.mp4", "render-job-subtitle-001", replace_subtitles=True)

    def test_render_preview_active_guard_is_atomic_and_same_key_replay_is_preserved(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-guard-tts-000001")
        draft, *_ = self.fixture._sync(self, "render-guard-sync-000001")
        approved = self.sync.approve(self.project["id"], draft["id"], draft["lock_version"], "render-guard-approve-001")
        selection = self.service._issue_output_selection(self.project["id"], "render-test-session", self.export_dir)
        render = self.service.create(self.project["id"], session_token="render-test-session",
            output_selection_id=selection["selection_id"], sync_plan_id=approved["id"], filename="guard.mp4",
            horizontal_flip=False, mute_original_audio=False, replace_subtitles=False, key="render-guard-create-0001")
        self.assertEqual(render["status"], "QUEUED")
        with self.assertRaisesRegex(JobConflict, "job_already_active"):
            self.service.create_preview(self.project["id"], sync_plan_id=approved["id"], horizontal_flip=False,
                mute_original_audio=False, replace_subtitles=False, key="preview-guard-create-001")
        replay = self.service.create(self.project["id"], session_token="render-test-session",
            output_selection_id=selection["selection_id"], sync_plan_id=approved["id"], filename="guard.mp4",
            horizontal_flip=False, mute_original_audio=False, replace_subtitles=False, key="render-guard-create-0001")
        self.assertEqual(replay["id"], render["id"])

    def test_output_selection_renewal_rechecks_session_project_and_directory_identity(self):
        selection = self.service._issue_output_selection(self.project["id"], "renew-test-session", self.export_dir)
        with closing(self.db.connect()) as connection:
            connection.execute("UPDATE render_output_selections SET expires_at=0 WHERE id_hash=?",
                (hashlib.sha256(selection["selection_id"].encode("ascii")).hexdigest(),))
        renewed = self.service.renew_output_selection(self.project["id"], "renew-test-session", selection["selection_id"])
        self.assertEqual(renewed["selection_id"], selection["selection_id"])
        self.assertEqual(renewed["display_path"], str(self.export_dir))
        self.assertGreater(renewed["expires_in_seconds"], 0)
        with self.assertRaisesRegex(RenderError, "selection_invalid"):
            self.service.renew_output_selection(self.project["id"], "different-session", selection["selection_id"])

    def test_reviewed_manual_fixed_plan_renders_vietnamese_captions_to_real_mp4(self):
        import av
        import numpy as np
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-fixed-tts-000001")
        draft_sync, *_ = self.fixture._sync(self, "render-fixed-sync-000001")
        approved = self.sync.approve(self.project["id"], draft_sync["id"], draft_sync["lock_version"], "render-fixed-approve-001")
        subtitle_draft = self.service.subtitle_reviews.save_manual_fixed(self.project["id"],
            sync_plan_id=approved["id"], rectangle=__import__("app.render_subtitles", fromlist=["NormalizedRect"]).NormalizedRect(.02,.64,.98,.98),
            intervals=[], expected_lock_version=0, idempotency_key="render-fixed-save-000001")
        reviewed = self.service.subtitle_reviews.approve(self.project["id"], expected_revision_id=subtitle_draft["revision_id"],
            expected_lock_version=subtitle_draft["lock_version"], expected_active_generation=0,
            idempotency_key="render-fixed-review-000001")
        job = self._create_service_job(approved["id"], "fixed-reviewed.mp4", "render-fixed-create-000001", replace_subtitles=True)
        self.assertEqual(job["status"], "QUEUED")
        self.assertTrue(self.worker.run_once())
        result = self.jobs.get_job(job["id"], self.project["id"])
        self.assertEqual(result["status"], "READY", result)
        destination = self.export_dir / "fixed-reviewed.mp4"
        self.assertTrue(destination.is_file())
        with closing(self.db.connect()) as connection:
            run = connection.execute("SELECT * FROM render_runs WHERE job_id=?", (job["id"],)).fetchone()
        snapshot = json.loads(run["input_snapshot"])
        self.assertEqual(snapshot["subtitle_review_revision_id"], reviewed["revision_id"])
        self.assertTrue(json.loads(run["options_json"])["replace_subtitles"])
        with av.open(str(destination)) as container:
            video = next(stream for stream in container.streams if stream.type == "video")
            frames = list(container.decode(video))
        self.assertGreaterEqual(len(frames), 1)
        rgb = frames[min(5, len(frames)-1)].to_ndarray(format="rgb24")
        self.assertEqual(rgb.shape[:2], (64, 96))
        mask_region = rgb[42:62, 2:9]
        self.assertLess(float(mask_region.mean()), 20.0, "confirmed mask must be black in the actual encoded MP4")
        caption_area = rgb[43:63, 12:84]
        self.assertGreater(int((caption_area.max(axis=2) > 200).sum()), 0,
                           "Vietnamese caption pixels must be present in the actual encoded MP4")

    def test_reviewed_dynamic_groups_render_real_mp4_and_keep_rejected_decisions(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-dynamic-tts-000001")
        draft_sync, *_ = self.fixture._sync(self, "render-dynamic-sync-000001")
        approved_sync = self.sync.approve(self.project["id"], draft_sync["id"], draft_sync["lock_version"], "render-dynamic-sync-approve-001")
        validated, deps = self.service.subtitle_reviews._context(self.project["id"], approved_sync["id"])
        with closing(self.db.connect()) as connection:
            run = connection.execute("SELECT id FROM tts_runs WHERE project_id=? AND manifest_artifact_id=?",
                (self.project["id"], validated.tts_manifest_artifact_id)).fetchone()
            unit = connection.execute("SELECT unit_id,source_segment_ids_json FROM tts_run_units WHERE project_id=? AND tts_run_id=? ORDER BY position LIMIT 1",
                (self.project["id"], run["id"])).fetchone()
        source_ids = json.loads(unit["source_segment_ids_json"])
        self.assertTrue(source_ids)
        accepted = SubtitleRegionEvent("dynamic-accepted", 100_000, 700_000, deps["display_width"],
            deps["display_height"], ((6, 42), (90, 42), (90, 62), (6, 62)), "欢迎",
            .9, .9, (source_ids[0],), (unit["unit_id"],), "APPROXIMATE", "REVIEW_REQUIRED")
        rejected = SubtitleRegionEvent("dynamic-rejected", 1_000_000, 1_400_000, deps["display_width"],
            deps["display_height"], ((8, 42), (92, 42), (92, 62), (8, 62)), "实验标签",
            .8, .8, (source_ids[0],), (unit["unit_id"],), "APPROXIMATE", "REVIEW_REQUIRED")
        plan = SubtitleRegionPlan(deps["source_sha256"], deps["display_width"], deps["display_height"],
            "synthetic-detector", "synthetic-recognizer", "synthetic-review-test", "2fps-test",
            (accepted, rejected), "REVIEW_REQUIRED", transcript_dependency_fingerprint=deps["transcript_fingerprint"],
            detection_mode="DYNAMIC_REGION", source_asset_id=deps["source_asset_id"])
        draft = self.service.subtitle_reviews._write_draft_revision(self.project["id"], approved_sync["id"], deps,
            plan, 0, "render-dynamic-draft-key-001", "dynamic-draft-digest", "subtitle_review:dynamic-test", "DYNAMIC_REGION")
        reviewed_draft = self.service.subtitle_reviews.save_dynamic_decisions(self.project["id"],
            sync_plan_id=approved_sync["id"], expected_revision_id=draft["revision_id"],
            expected_lock_version=draft["lock_version"], decisions=[
                {"event_id": accepted.event_id, "decision": "ACCEPT", "translation_unit_ids": [unit["unit_id"]]},
                {"event_id": rejected.event_id, "decision": "REJECT"}],
            idempotency_key="render-dynamic-decisions-001")
        self.assertEqual(len(reviewed_draft["plan"]["events"]), 2)
        self.assertIn(["review_decision:dynamic-rejected", "REJECT"], reviewed_draft["plan"]["calibration_metadata"])
        active = self.service.subtitle_reviews.approve(self.project["id"], expected_revision_id=reviewed_draft["revision_id"],
            expected_lock_version=reviewed_draft["lock_version"], expected_active_generation=0,
            idempotency_key="render-dynamic-approved-001")
        active_plan, _active_revision = self.service.subtitle_reviews.active_plan(self.project["id"], approved_sync["id"])
        self.assertEqual([event.event_id for event in active_plan.events], [accepted.event_id])
        job = self._create_service_job(approved_sync["id"], "dynamic-reviewed.mp4", "render-dynamic-create-001", replace_subtitles=True)
        self.assertTrue(self.worker.run_once())
        completed = self.jobs.get_job(job["id"], self.project["id"])
        self.assertEqual(completed["status"], "READY", completed)
        with closing(self.db.connect()) as connection:
            run_row = connection.execute("SELECT verification_json,input_snapshot FROM render_runs WHERE job_id=?", (job["id"],)).fetchone()
        self.assertEqual(json.loads(run_row["input_snapshot"])["subtitle_review_revision_id"], active["revision_id"])
        self.assertGreater(json.loads(run_row["verification_json"])["decoded_frames"], 0)
        self.assertGreater((self.export_dir / "dynamic-reviewed.mp4").stat().st_size, 0)

    @unittest.skipUnless(Path(r"D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe").is_file()
                         and Path(r"D:\AI\PaddleOCR-manual\models\PP-OCRv5_mobile_det_infer").is_dir()
                         and Path(r"D:\AI\PaddleOCR-manual\models\PP-OCRv5_mobile_rec_infer").is_dir(),
                         "isolated offline PaddleOCR Python/models are not installed")
    def test_real_paddle_fixed_and_dynamic_preparation_jobs(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-ocr-tts-000001")
        sync_draft, *_ = self.fixture._sync(self, "render-ocr-sync-000001")
        approved = self.sync.approve(self.project["id"], sync_draft["id"], sync_draft["lock_version"], "render-ocr-sync-approve-001")
        worker = SubtitlePreparationWorker(self.service.subtitle_reviews, self.artifacts)
        worker.python = Path(r"D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe")
        worker.models = Path(r"D:\AI\PaddleOCR-manual\models")
        results = []
        for mode in ("FIXED_REGION", "DYNAMIC_REGION"):
            job = self.service.subtitle_reviews.create_preparation_job(self.project["id"], sync_plan_id=approved["id"],
                detection_mode=mode, idempotency_key=f"render-ocr-prep-{mode.lower()}-001")
            self.assertTrue(worker.run_once())
            result = self.service.subtitle_reviews.preparation_result(self.project["id"], job["id"], self.artifacts)
            self.assertEqual(result["job"]["status"], "READY", f"{result['job']}\n{worker.last_worker_diagnostic}")
            self.assertEqual(result["result"]["detection_mode"], mode)
            self.assertGreater(result["result"]["sampled_frame_count"], 0)
            if mode == "FIXED_REGION":
                self.assertIn("fixed_calibration", result["result"])
            results.append(result)
        self.assertEqual([item["result"]["detection_mode"] for item in results], ["FIXED_REGION", "DYNAMIC_REGION"])

    def test_preview_job_uses_production_render_engine_and_keeps_stage_pointer(self):
        self.fixture._ready_tts(self, (9_600, 21_120, 16_800), key="render-preview-tts-000001")
        sync_draft, *_ = self.fixture._sync(self, "render-preview-sync-000001")
        approved = self.sync.approve(self.project["id"], sync_draft["id"], sync_draft["lock_version"], "render-preview-sync-approve-001")
        subtitle_draft = self.service.subtitle_reviews.save_manual_fixed(self.project["id"], sync_plan_id=approved["id"],
            rectangle=__import__("app.render_subtitles", fromlist=["NormalizedRect"]).NormalizedRect(.04,.64,.96,.96),
            intervals=[], expected_lock_version=0, idempotency_key="render-preview-subtitle-001")
        self.service.subtitle_reviews.approve(self.project["id"], expected_revision_id=subtitle_draft["revision_id"],
            expected_lock_version=subtitle_draft["lock_version"], expected_active_generation=0,
            idempotency_key="render-preview-subtitle-approve-001")
        preview = self.service.create_preview(self.project["id"], sync_plan_id=approved["id"], horizontal_flip=True,
            mute_original_audio=False, replace_subtitles=True, key="render-preview-create-000001")
        with closing(self.db.connect()) as connection:
            before = connection.execute("SELECT pointer_generation,active_artifact_id FROM stage_pointers WHERE project_id=? AND stage='render'", (self.project["id"],)).fetchone()
        preview_worker = RenderWorker(self.service, job_kind="render_preview")
        self.assertTrue(preview_worker.run_once())
        completed = self.jobs.get_job(preview["id"], self.project["id"])
        self.assertEqual(completed["status"], "READY", completed)
        with closing(self.db.connect()) as connection:
            after = connection.execute("SELECT pointer_generation,active_artifact_id FROM stage_pointers WHERE project_id=? AND stage='render'", (self.project["id"],)).fetchone()
            artifact = connection.execute("SELECT id,kind,verification_metadata_json FROM artifacts WHERE producer_job_id=?", (preview["id"],)).fetchone()
            self.assertFalse(connection.execute("SELECT 1 FROM render_runs WHERE job_id=?", (preview["id"],)).fetchone())
        self.assertEqual(dict(before) if before else None, dict(after) if after else None)
        self.assertEqual(artifact["kind"], "render_preview_mp4")
        metadata = json.loads(artifact["verification_metadata_json"])
        self.assertLessEqual(metadata["duration_us"], 10_000_000)


if __name__ == "__main__":
    unittest.main()
