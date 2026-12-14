from __future__ import annotations

from array import array
import hashlib
from importlib import import_module
import json
from pathlib import Path
import subprocess
import time
import unittest
import uuid
import wave
from unittest.mock import patch

from app.artifacts import ArtifactError
from app.sync import SyncError, SyncService, SyncWorker
from app.sync_domain import SyncPolicy
from app.recovery import StartupRecovery
from app.translation_revisions import TranslationRevisionService
from app.tts import TTSService, TTSWorker
from app.main import create_app


class SyntheticVieNeuRuntimeFactory:
    """Creates deterministic local WAV input for the real TTS and SYNC media paths."""

    def __init__(self):
        self.durations = (9_600, 21_120, 26_400)
        self.inference_calls = 0

    def __call__(self, scratch: Path, cancelled):
        owner = self

        class Runtime:
            inference_calls = 0
            peak_torch_bytes = 0

            def __init__(self):
                self.scratch = scratch

            def start(self, mode):
                return {"ready": True, "cuda": False, "voices": [{"id": "Hải Đăng"}, {"id": "Minh Đức"}],
                        "identity": {"model_revision": "sync-synthetic-fixture", "sdk": "test-fixture"}}

            def synthesize(self, texts, voice, batch_size):
                owner.inference_calls += 1
                outputs = []
                for index, _text in enumerate(texts):
                    path = scratch / f"sync-fixture-{uuid.uuid4().hex}.wav"
                    count = owner.durations[index]
                    samples = array("h", ([1800, -1800] * ((count + 1) // 2))[:count])
                    with wave.open(str(path), "wb") as output:
                        output.setparams((1, 2, 48_000, 0, "NONE", "not compressed"))
                        output.writeframes(samples.tobytes())
                    outputs.append(path)
                self.inference_calls += 1
                return outputs

            def close(self):
                pass

        return Runtime()


class SyncRuntimeIntegrationTests(unittest.TestCase):
    """Exercises the real SyncWorker/FFmpeg path using only temporary synthetic media."""

    def setUp(self):
        self.translation_fixture = getattr(import_module("tests.test_translation"), "TranslationTests")
        self.translation_fixture.setUp(self)
        # Move the final synthetic Unit to the source boundary so its available gap is zero.
        draft = self.transcripts.create_draft(self.project["id"], source_run_id=None,
            parent_revision_id=self.accepted["id"], idempotency_key="sync-transcript-timing-draft-01")
        saved = self.transcripts.save_edits(self.project["id"], draft["id"], draft["lock_version"],
            [{"row_id": draft["segments"][2]["row_id"], "start_us": 1_750_000, "end_us": 2_000_000}],
            "sync-transcript-timing-save-01")
        self.accepted = self.transcripts.accept(self.project["id"], draft["id"], saved["lock_version"],
            self.accepted["id"], "sync-transcript-timing-accept-01")
        self.translation_run_id, _provider = self.translation_fixture._ready_single_pass_translation(self)
        self.revisions = TranslationRevisionService(self.db)
        self.accepted = self.revisions.accept_original(self.project["id"], self.translation_run_id,
            None, "sync-fixture-accept-original-001")
        self.runtime = SyntheticVieNeuRuntimeFactory()
        self.tts = TTSService(self.db, self.jobs, self.artifacts, self.revisions, runtime_factory=self.runtime)
        self.tts_worker = TTSWorker(self.tts)
        self.sync = SyncService(self.db, self.jobs, self.artifacts, self.media, self.revisions, self.tts)
        self.sync_worker = SyncWorker(self.sync)

    def tearDown(self):
        self.translation_fixture.tearDown(self)

    def _accept_distinct_revision(self, suffix):
        editor = self.revisions.editor_state(self.project["id"], self.translation_run_id)
        parent = editor["accepted"]
        draft = self.revisions.create_draft(self.project["id"], self.translation_run_id, parent["id"])
        edits = [{"unit_id": item["unit_id"], "text": f"{item['final_text']} {suffix}"}
                 for item in draft["units"]]
        saved = self.revisions.save_draft(self.project["id"], self.translation_run_id, draft["id"],
            draft["lock_version"], edits, f"sync-rev-save-{suffix}-00001")
        self.accepted = self.revisions.accept_draft(self.project["id"], self.translation_run_id, draft["id"],
            saved["lock_version"], parent["id"], f"sync-rev-accept-{suffix}-0001")
        return self.accepted

    def _ready_tts(self, durations, *, key, voice="Hải Đăng", speed=1.2, batch_size=16, new_revision=False):
        if new_revision:
            self._accept_distinct_revision(key.replace("-", "")[:10])
        self.runtime.durations = durations
        created = self.tts.create_batch(self.project["id"], self.accepted["id"],
            {"voice": voice, "speed": speed, "batch_size": batch_size}, key)
        self.assertTrue(self.tts_worker.run_once())
        run = self.tts.get_run(self.project["id"], created["run_id"])
        self.assertEqual(run["status"], "READY", run)
        self.assertEqual(run["progress"]["ready_units"], 3)
        return run

    def _sync(self, key, *, extended=False, overrides=None):
        job = self.sync.create_job(self.project["id"], SyncPolicy(extended_limits_enabled=extended),
            key, overrides=overrides)["job"]
        inference_calls = self.runtime.inference_calls
        calls = 0
        materialized = 0
        real_popen = subprocess.Popen
        real_materialize = self.sync_worker._materialize

        def counted_popen(*args, **kwargs):
            nonlocal calls
            argv = args[0] if args else kwargs.get("args")
            if (argv and Path(str(argv[0])).resolve() == Path(self.ffmpeg).resolve()
                    and any(str(argument).startswith("atempo=") for argument in argv)):
                calls += 1
            return real_popen(*args, **kwargs)

        def counted_materialize(*args, **kwargs):
            nonlocal materialized
            materialized += 1
            return real_materialize(*args, **kwargs)

        started = time.perf_counter()
        with patch("app.sync.subprocess.Popen", side_effect=counted_popen), \
             patch.object(self.sync_worker, "_materialize", side_effect=counted_materialize):
            self.assertTrue(self.sync_worker.run_once())
        wall = time.perf_counter() - started
        completed = self.jobs.get_job(job["id"], self.project["id"])
        self.assertEqual(completed["status"], "READY", completed)
        self.assertEqual(self.runtime.inference_calls, inference_calls, "SYNC worker must not invoke VieNeu")
        plan = self.sync.get_plan(self.project["id"], self.sync.plans(self.project["id"])[0]["id"])
        return plan, calls, materialized - calls, wall

    def _retry_after_restart(self, key):
        started = time.perf_counter()
        job = self.sync.create_job(self.project["id"], SyncPolicy(), key)["job"]
        claimed = self.jobs.claim_next_job("adaptive_sync")
        self.assertEqual(claimed["id"], job["id"])
        StartupRecovery(self.db, self.jobs, self.artifacts).reconcile()
        self.assertEqual(self.jobs.get_job(job["id"], self.project["id"])["status"], "INTERRUPTED")
        self.jobs.retry_job(job["id"], "INTERRUPTED", "sync-restart-retry-key-0001")
        calls = materialized = 0
        real_popen = subprocess.Popen
        real_materialize = self.sync_worker._materialize

        def counted_popen(*args, **kwargs):
            nonlocal calls
            argv = args[0] if args else kwargs.get("args")
            if (argv and Path(str(argv[0])).resolve() == Path(self.ffmpeg).resolve()
                    and any(str(argument).startswith("atempo=") for argument in argv)):
                calls += 1
            return real_popen(*args, **kwargs)

        def counted_materialize(*args, **kwargs):
            nonlocal materialized
            materialized += 1
            return real_materialize(*args, **kwargs)

        with patch("app.sync.subprocess.Popen", side_effect=counted_popen), \
             patch.object(self.sync_worker, "_materialize", side_effect=counted_materialize):
            self.assertTrue(self.sync_worker.run_once())
        completed = self.jobs.get_job(job["id"], self.project["id"])
        self.assertEqual(completed["status"], "READY")
        self.assertEqual(len(completed["attempts"]), 2)
        plan = self.sync.get_plan(self.project["id"], self.sync.plans(self.project["id"])[0]["id"])
        return plan, calls, materialized - calls, time.perf_counter() - started

    def test_real_worker_actions_sample_hash_cache_and_approval(self):
        # Raw lengths produce keep, gap and audio-only tempo outcomes for the real source windows.
        normal_tts = self._ready_tts((9_600, 21_120, 16_800), key="sync-tts-normal-000001")
        inference_calls_after_tts = self.runtime.inference_calls
        plan, calls, cache_hits, wall = self._sync("sync-worker-normal-000001")
        unit_rows = plan["plan"]["units"]
        self.assertEqual([row["action"] for row in unit_rows], ["KEEP_ORIGINAL", "USE_GAP", "AUDIO_TEMPO_ONLY"], unit_rows)
        self.assertEqual(unit_rows[0]["audio_rate_centi"], 120)
        self.assertEqual(unit_rows[2]["audio_rate_centi"], 145)
        self.assertLessEqual(unit_rows[2]["audio_duration_us"], unit_rows[2]["source_end_us"] - unit_rows[2]["source_start_us"])
        self.assertGreaterEqual(calls, 2, "estimated 1.40x overrun must retry the next actual candidate at 1.45x")
        self.assertEqual(self.runtime.inference_calls, inference_calls_after_tts,
                         "SYNC must not call the VieNeu inference runtime")
        for row in unit_rows:
            artifact = self.artifacts.verify_ready(row["audio_artifact_id"], self.project["id"])
            content = self.artifacts._path(artifact["managed_relative_path"]).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), row["audio_sha256"])
            self.assertEqual(artifact["sha256"], row["audio_sha256"])
            self.assertEqual(artifact["verification_metadata"]["sample_count"], row["sample_count"])
        intervals = plan["plan"]["time_map"]
        self.assertEqual(intervals[0]["source_start_us"], 0)
        self.assertEqual(intervals[-1]["source_end_us"], plan["plan"]["source_duration_us"])
        for left, right in zip(intervals, intervals[1:]):
            self.assertEqual(left["source_end_us"], right["source_start_us"])
            self.assertEqual(left["output_end_us"], right["output_start_us"])
        self.assertEqual(plan["plan"]["conflict_count"], 0)

        first_rows = [(r["unit_id"], r["action"], r["audio_rate_centi"], r["audio_sha256"],
                       r["output_onset_us_numerator"], r["output_onset_us_denominator"]) for r in unit_rows]
        self.assertEqual(plan["lock_version"], 1)
        approved = self.sync.approve(self.project["id"], plan["id"], plan["lock_version"], "sync-approve-good-00001")
        self.assertEqual(approved["status"], "APPROVED")
        self.assertEqual(approved["lock_version"], 2)
        with self.assertRaisesRegex(SyncError, "revision_conflict"):
            self.sync.approve(self.project["id"], plan["id"], plan["lock_version"], "sync-approve-stale-00001")

        # New Job with identical raw-WAV/rate identities must reuse ready adjusted audio.
        cached_plan, cached_calls, replay_cache_hits, replay_wall = self._retry_after_restart("sync-worker-cache-000001")
        cached_rows = cached_plan["plan"]["units"]
        second_rows = [(r["unit_id"], r["action"], r["audio_rate_centi"], r["audio_sha256"],
                        r["output_onset_us_numerator"], r["output_onset_us_denominator"]) for r in cached_rows]
        self.assertEqual(first_rows, second_rows)
        self.assertEqual(cached_calls, 0, "cached adjusted WAV must not invoke FFmpeg again")
        self.assertEqual(replay_cache_hits, 2, "both measured candidates must be reused from the artifact cache")

        manual, manual_calls, manual_cache, manual_wall = self._sync("sync-worker-manual-offset-01",
            overrides={unit_rows[0]["unit_id"]: {"offset_us": 50_000, "video_rate_centi": 85}})
        self.assertEqual(manual_calls, 0)
        self.assertEqual(manual["plan"]["units"][0]["output_onset_us_numerator"], 150_000)
        self.assertEqual(manual["plan"]["units"][1]["output_onset_us_numerator"], 544_117)
        self.assertLess(manual["plan"]["units"][0]["output_end_sample"],
                        manual["plan"]["units"][1]["output_start_sample"])

        # The real worker recalculates the measured plan as the input audio is made longer.
        balanced_tts = self._ready_tts((9_600, 21_120, 17_760), key="sync-tts-balanced-0001", voice="Minh Đức")
        balanced, balanced_calls, balanced_cache, balanced_wall = self._sync("sync-worker-balanced-0001")
        with self.assertRaisesRegex(SyncError, "sync_plan_stale"):
            self.sync.approve(self.project["id"], plan["id"], approved["lock_version"],
                              "sync-approve-stale-tts-0001")
        self.assertEqual(balanced["plan"]["units"][2]["action"], "BALANCED_AUDIO_VIDEO")
        self.assertGreater(balanced_calls, 0)

        video_only_tts = self._ready_tts((9_600, 21_120, 19_200), key="sync-tts-video-only-001",
            speed=1.5, new_revision=True)
        video_only, video_only_calls, video_only_cache, video_only_wall = self._sync("sync-worker-video-only-001")
        self.assertEqual(video_only["plan"]["units"][2]["action"], "VIDEO_SLOWDOWN_ONLY")
        self.assertLess(video_only["plan"]["units"][2]["video_rate_numerator"],
                        video_only["plan"]["units"][2]["video_rate_denominator"])
        self.assertEqual(video_only["plan"]["units"][2]["audio_rate_centi"], 150)
        with self.assertRaisesRegex(SyncError, "sync_plan_stale"):
            self.sync.approve(self.project["id"], balanced["id"], balanced["lock_version"],
                              "sync-approve-stale-translation-01")

        extended_tts = self._ready_tts((9_600, 21_120, 23_520), key="sync-tts-extended-001", new_revision=True)
        extended, extended_calls, extended_cache, extended_wall = self._sync("sync-worker-extended-001", extended=True)
        self.assertTrue(extended["plan"]["units"][2]["extended"])
        self.assertGreaterEqual(extended["plan"]["units"][2]["video_rate_numerator"] * 100,
                                75 * extended["plan"]["units"][2]["video_rate_denominator"])
        self.assertGreater(extended_calls, 0)

        conflict_tts = self._ready_tts((9_600, 21_120, 26_400), key="sync-tts-conflict-001", new_revision=True)
        conflict, conflict_calls, conflict_cache, conflict_wall = self._sync("sync-worker-conflict-001", extended=True)
        self.assertGreater(conflict["conflict_count"], 0)
        with self.assertRaisesRegex(SyncError, "not_approvable"):
            self.sync.approve(self.project["id"], conflict["id"], conflict["lock_version"],
                              "sync-approve-conflict-001")

        queued = self.sync.create_job(self.project["id"], SyncPolicy(extended_limits_enabled=True),
            "sync-worker-cancel-queued-001")["job"]
        cancelled = self.jobs.request_cancel(queued["id"], "sync-worker-cancel-request-01")
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertFalse(self.sync_worker.run_once())

        source = self.media.list_assets(self.project["id"])[0]
        self.media.delete_asset(self.project["id"], source["id"], source["lock_version"], "sync-test-source-stale-01")
        with self.assertRaisesRegex(SyncError, "sync_source_unavailable"):
            self.sync.approve(self.project["id"], balanced["id"], balanced["lock_version"],
                              "sync-approve-stale-source-01")

        corrupt = self.artifacts.verify_ready(unit_rows[2]["audio_artifact_id"], self.project["id"])
        corrupt_path = self.artifacts._path(corrupt["managed_relative_path"])
        corrupt_path.write_bytes(b"corrupt synthetic sync audio")
        with self.assertRaises(ArtifactError):
            self.sync.open_audio(self.project["id"], plan["id"], unit_rows[2]["unit_id"])
        missing = self.artifacts.verify_ready(unit_rows[0]["audio_artifact_id"], self.project["id"])
        self.artifacts._path(missing["managed_relative_path"]).unlink()
        with self.assertRaises(ArtifactError):
            self.sync.open_audio(self.project["id"], plan["id"], unit_rows[0]["unit_id"])

        profiles = (("normal_retry_keep_gap_audio_only", normal_tts, plan, calls, cache_hits, wall),
                    ("restart_retry_cache_replay", normal_tts, cached_plan, cached_calls, replay_cache_hits, replay_wall),
                    ("manual_rate_offset", normal_tts, manual, manual_calls, manual_cache, manual_wall),
                    ("balanced", balanced_tts, balanced, balanced_calls, balanced_cache, balanced_wall),
                    ("video_slowdown_only", video_only_tts, video_only, video_only_calls, video_only_cache, video_only_wall),
                    ("extended", extended_tts, extended, extended_calls, extended_cache, extended_wall),
                    ("conflict", conflict_tts, conflict, conflict_calls, conflict_cache, conflict_wall))
        records = []
        for name, tts_run, sync_plan, ffmpeg_calls, hits, seconds in profiles:
            original = {item["unit_id"]: item["artifact"]["duration_us"] for item in tts_run["units"]}
            units_metrics = [{"unit_id": row["unit_id"], "source_start_us": row["source_start_us"],
                "source_end_us": row["source_end_us"], "original_effective_duration_us": original[row["unit_id"]],
                "selected_audio_rate_centi": row["audio_rate_centi"], "actual_sample_count": row["sample_count"],
                "actual_adjusted_duration_us": row["audio_duration_us"],
                "video_rate": f"{row['video_rate_numerator']}/{row['video_rate_denominator']}",
                "output_onset_us": (row["output_onset_us_numerator"], row["output_onset_us_denominator"]),
                "planned_action": row["action"], "conflict_code": row["conflict_code"]} for row in sync_plan["plan"]["units"]]
            records.append({"profile": name, "units": units_metrics,
                "source_duration_us": sync_plan["plan"]["source_duration_us"],
                "planned_output_duration_us": sync_plan["plan"]["output_duration_us"],
                "total_video_extension_us": sync_plan["plan"]["total_extension_us"],
                "ffmpeg_atempo_invocations": ffmpeg_calls, "cache_hits": hits,
                "wall_clock_seconds": round(seconds, 4)})
        print("SYNC_RUNTIME_METRICS=" + json.dumps(records, sort_keys=True))

    def test_status_preserves_approved_plan_on_unknown_read_and_stales_confirmed_identity_change(self):
        self._ready_tts((9_600, 21_120, 16_800), key="sync-tts-status-guard-01")
        plan, *_ = self._sync("sync-status-guard-job-01")
        approved = self.sync.approve(self.project["id"], plan["id"], plan["lock_version"],
                                     "sync-status-guard-approve-01")
        history = self.sync.plans(self.project["id"])
        self.assertEqual(history[0]["job_id"], plan["producer_job_id"])

        with patch.object(self.media, "get_processing_source", side_effect=SyncError("temporary_read_failure")):
            status = self.sync.status(self.project["id"])
        self.assertEqual(status["current_plan"]["id"], approved["id"])
        self.assertEqual(self.sync.get_plan(self.project["id"], approved["id"])["status"], "APPROVED")

        processing = self.media.get_processing_source(self.project["id"], auto_select_single=False)
        changed = {**processing, "generation": processing["generation"] + 1}
        with patch.object(self.media, "get_processing_source", return_value=changed):
            status = self.sync.status(self.project["id"])
        self.assertIsNone(status["current_plan"])
        self.assertEqual(self.sync.get_plan(self.project["id"], approved["id"])["status"], "STALE")

    def test_sync_api_session_csrf_and_project_isolation(self):
        from fastapi.testclient import TestClient
        other_project, _ = self.db.create_project("Other fixture project", "sync-api-other-project-0001")
        app = create_app("sync-api-bootstrap-secret", data_root=self.db.data_root)
        headers = {"Origin": "http://127.0.0.1:5173", "Sec-Fetch-Site": "same-origin"}
        with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50124)) as client:
            denied = client.get(f"/api/v1/projects/{self.project['id']}/sync/status", headers=headers)
            self.assertEqual(denied.status_code, 401)
            bootstrap = client.post("/api/v1/session/bootstrap",
                headers={**headers, "Content-Type": "application/json", "X-Local-Bootstrap": "sync-api-bootstrap-secret"}, json={})
            self.assertEqual(bootstrap.status_code, 200)
            no_csrf = client.post(f"/api/v1/projects/{self.project['id']}/sync/jobs",
                headers={**headers, "Content-Type": "application/json", "Idempotency-Key": "sync-api-no-csrf-0001"},
                json={"policy": {}})
            self.assertEqual(no_csrf.status_code, 403)
            status = client.get(f"/api/v1/projects/{self.project['id']}/sync/status", headers=headers)
            self.assertEqual(status.status_code, 200)
            foreign_plan = client.get(f"/api/v1/projects/{other_project['id']}/sync/plans/{uuid.uuid4()}", headers=headers)
            self.assertEqual(foreign_plan.status_code, 404)
            self.assertEqual(foreign_plan.json()["error"]["code"], "sync_plan_not_found")


if __name__ == "__main__":
    unittest.main()
