"""Local adaptive synchronization planning and durable Job worker."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from app.artifacts import ArtifactError, ArtifactPublicationService
from app.database import Database, IdempotencyConflict, utc_now
from app.jobs import JobConflict, JobInputError, JobNotFound, JobService
from app.media import FFprobe, MediaError, MediaImportService
from app.sync_domain import (CanonicalTimeMap, SyncInputError, SyncPolicy, SyncUnitInput,
                             SyncUnitPlan, build_time_map, plan_units)
from app.translation_revisions import TranslationRevisionService
from app.tts import TTSService, VieNeuWavValidator


class SyncError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SyncManifestValidator:
    version = "sync-plan-manifest-json-v1"

    def validate(self, path: Path) -> Mapping[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("schema_version") != 1 or value.get("kind") != "adaptive_sync_plan":
                raise ValueError
            if not isinstance(value.get("units"), list) or not isinstance(value.get("time_map"), list):
                raise ValueError
            if len(value["units"]) > 20_000 or len(value["time_map"]) > 40_000:
                raise ValueError
            return {"schema_version": 1, "unit_count": len(value["units"]),
                    "conflict_count": int(value.get("conflict_count", 0)), "verified": True}
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ArtifactError("sync_manifest_invalid") from exc


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _dependency_identity(inputs: dict[str, Any]) -> dict[str, Any]:
    source = inputs["source"]
    return {"source": {key: source[key] for key in ("asset_id", "sha256", "file_size", "generation")},
            "translation_revision_id": inputs["run"]["translation_revision_id"],
            "translation_fingerprint": inputs["run"]["revision_fingerprint"],
            "translation_generation": inputs["revision_generation"], "tts_run_id": inputs["run"]["id"],
            "tts_input_fingerprint": inputs["run"]["input_fingerprint"],
            "tts_manifest_artifact_id": inputs["manifest"]["id"], "tts_manifest_sha256": inputs["manifest"]["sha256"]}


class SyncService:
    def __init__(self, database: Database, jobs: JobService, artifacts: ArtifactPublicationService,
                 media: MediaImportService, revisions: TranslationRevisionService, tts: TTSService):
        self.database, self.jobs, self.artifacts = database, jobs, artifacts
        self.media, self.revisions, self.tts = media, revisions, tts
        self.ffprobe = media.ffprobe
        self.wav_validator = VieNeuWavValidator()
        self.artifacts.validators.update({"sync_audio": self.wav_validator,
                                          "sync_plan_manifest": SyncManifestValidator()})

    def _current_inputs(self, project_id: str) -> dict[str, Any]:
        processing = self.media.get_processing_source(project_id, auto_select_single=False)
        asset = processing.get("asset")
        if not asset or processing["status"] != "READY":
            raise SyncError("sync_source_unavailable")
        run = self.tts.latest_run(project_id)
        if not run or run.get("status") != "READY" or not run.get("is_active"):
            raise SyncError("sync_tts_run_not_current")
        accepted_state = self.revisions.editor_state(project_id, run["translation_run_id"])
        accepted = accepted_state.get("accepted")
        if (not accepted_state.get("run_is_current") or not accepted or accepted.get("status") != "ACCEPTED"
                or accepted.get("id") != run["translation_revision_id"]):
            raise SyncError("sync_translation_revision_stale")
        if asset["id"] != run["source_asset_id"]:
            raise SyncError("sync_source_changed")
        manifest = self.artifacts.verify_ready(run["manifest_artifact_id"], project_id)
        units = run.get("units", [])
        if not units or len(units) != run["progress"]["total_units"] or run["progress"]["ready_units"] != len(units):
            raise SyncError("sync_tts_units_incomplete")
        if not run["adapter_version"].startswith("vieneu-"):
            raise SyncError("sync_tts_provider_unsupported")
        for unit in units:
            if unit["status"] != "READY" or not unit.get("artifact") or not unit.get("raw_artifact_id"):
                raise SyncError("sync_audio_artifact_missing")
            try:
                self.artifacts.verify_ready(unit["artifact_id"], project_id)
                self.artifacts.verify_ready(unit["raw_artifact_id"], project_id)
            except ArtifactError as exc:
                raise SyncError("sync_audio_artifact_corrupt") from exc
            if not unit.get("raw_duration_us") or not unit["artifact"].get("sample_count"):
                raise SyncError("sync_audio_metadata_invalid")
        source = self.media.get_transcription_source(project_id, asset["id"])
        if not self.media.verify_transcription_source(source):
            raise SyncError("sync_source_changed")
        try:
            video_timeline = self.ffprobe.probe(source["path"])
        except MediaError as exc:
            raise SyncError(exc.code) from exc
        source_duration = video_timeline.get("video_presentation_duration_us")
        source_offset = video_timeline.get("video_presentation_start_us", 0)
        if type(source_duration) is not int or source_duration <= 0:
            raise SyncError("sync_video_timeline_invalid")
        # ASR timestamps are relative to the format origin. Preserve that coordinate convention;
        # a non-zero video start is represented as an unchanged lead-in in the TimeMap.
        source_duration += source_offset
        for unit in units:
            unit["start_us"] = int(unit["start_us"])
            unit["end_us"] = int(unit["end_us"])
            if unit["start_us"] < source_offset:
                raise SyncError("sync_video_boundary_invalid")
        source_snapshot = {"asset_id": asset["id"], "sha256": asset["sha256"],
                           "file_size": asset["file_size"], "generation": processing["generation"],
                           "duration_us": source_duration, "presentation_start_us": source_offset,
                           "time_base": video_timeline.get("video_time_base"),
                           "avg_frame_rate": video_timeline.get("video_avg_frame_rate"),
                           "r_frame_rate": video_timeline.get("video_r_frame_rate"),
                           "nb_frames": video_timeline.get("video_nb_frames"),
                           "rotation": video_timeline.get("video_rotation")}
        return {"source": source_snapshot, "run": run, "units": units,
                "revision": accepted, "manifest": manifest,
                "revision_generation": accepted_state["active_generation"]}

    def _preflight_metadata(self, project_id: str) -> dict[str, Any]:
        """Cheap request-time preflight; full file hashes and decode verification run in the worker."""
        processing = self.media.get_processing_source(project_id, auto_select_single=False)
        asset = processing.get("asset")
        run = self.tts.latest_run(project_id)
        if not asset or processing["status"] != "READY":
            raise SyncError("sync_source_unavailable")
        if not run or run.get("status") != "READY" or not run.get("is_active") or asset["id"] != run["source_asset_id"]:
            raise SyncError("sync_tts_run_not_current")
        state = self.revisions.editor_state(project_id, run["translation_run_id"])
        accepted = state.get("accepted")
        if not state.get("run_is_current") or not accepted or accepted.get("id") != run["translation_revision_id"]:
            raise SyncError("sync_translation_revision_stale")
        if run["progress"]["ready_units"] != run["progress"]["total_units"] or not run["progress"]["total_units"]:
            raise SyncError("sync_tts_units_incomplete")
        with closing(self.database.connect()) as connection:
            manifest = connection.execute("SELECT id,sha256,status FROM artifacts WHERE project_id=? AND id=? AND kind='tts_run_manifest'", (project_id, run["manifest_artifact_id"])).fetchone()
        if not manifest or manifest["status"] != "READY" or not manifest["sha256"]:
            raise SyncError("sync_tts_manifest_unavailable")
        return {"source": {"asset_id": asset["id"], "sha256": asset["sha256"], "file_size": asset["file_size"], "generation": processing["generation"]},
                "run": run, "revision_generation": state["active_generation"],
                "manifest": dict(manifest), "unit_count": run["progress"]["total_units"]}

    def create_job(self, project_id: str, policy: SyncPolicy, idempotency_key: str,
                   overrides: dict[str, dict[str, int | None]] | None = None,
                   *, parent_plan_id: str | None = None, expected_lock_version: int | None = None) -> dict[str, Any]:
        try:
            project_id = str(uuid.UUID(project_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise SyncError("invalid_project_id") from exc
        try:
            policy.validate()
            self.jobs.validate_idempotency_key(idempotency_key)
            overrides = overrides or {}
            if parent_plan_id:
                parent = self.get_plan(project_id, parent_plan_id)
                if parent["lock_version"] != expected_lock_version or parent["status"] not in {"DRAFT", "CONFLICT"}:
                    raise SyncError("sync_plan_revision_conflict")
            inputs = self._preflight_metadata(project_id)
        except (SyncInputError, JobInputError) as exc:
            raise SyncError(str(exc)) from exc
        except JobNotFound as exc:
            raise SyncError("project_not_found") from exc
        dependency_snapshot = _dependency_identity(inputs)
        snapshot = {"schema_version": 1, "kind": "adaptive_sync", "policy": json.loads(policy.canonical_json()),
                    "dependencies": dependency_snapshot, "unit_count": inputs["unit_count"],
                    "overrides": overrides, "parent_plan_id": parent_plan_id}
        def guard_parent(connection, _job_id):
            if parent_plan_id:
                row = connection.execute("SELECT status,lock_version FROM sync_plans WHERE project_id=? AND id=?", (project_id, parent_plan_id)).fetchone()
                if not row or row["lock_version"] != expected_lock_version or row["status"] not in {"DRAFT", "CONFLICT"}:
                    raise SyncError("sync_plan_revision_conflict")
        try:
            job = self.jobs.create_job(project_id, "adaptive_sync", snapshot, idempotency_key,
                                       creation_hook=guard_parent if parent_plan_id else None)
        except IdempotencyConflict as exc:
            raise SyncError("idempotency_key_reused") from exc
        except (JobConflict, JobInputError, JobNotFound) as exc:
            raise SyncError(getattr(exc, "code", "sync_job_conflict")) from exc
        return {"job": job}

    def status(self, project_id: str) -> dict[str, Any]:
        readiness = {"ready": False, "error_code": None}
        processing = None
        run = None
        accepted_state = None
        try:
            processing = self.media.get_processing_source(project_id, auto_select_single=False)
            run = self.tts.latest_run(project_id)
            accepted_state = self.revisions.editor_state(project_id, run["translation_run_id"]) if run else None
            accepted = accepted_state.get("accepted") if accepted_state else None
            if processing.get("asset") and processing["status"] == "READY" and run and accepted_state.get("run_is_current") and accepted and accepted.get("id") == run["translation_revision_id"] and run["progress"]["ready_units"] == run["progress"]["total_units"]:
                readiness = {"ready": True, "error_code": None, "unit_count": run["progress"]["total_units"],
                             "tts_run_id": run["id"], "source_duration_us": processing["asset"]["metadata"].get("duration_us")}
            else:
                readiness["error_code"] = "sync_inputs_not_ready"
        except (SyncError, JobNotFound, ArtifactError, KeyError) as exc:
            readiness["error_code"] = getattr(exc, "code", "sync_preflight_failed")
        with closing(self.database.connect()) as connection:
            active = connection.execute("""SELECT p.id,p.status,p.plan_generation,p.plan_sha256,p.conflict_count,p.created_at,p.approved_at
                FROM project_active_sync_plans a JOIN sync_plans p ON p.id=a.plan_id AND p.project_id=a.project_id
                WHERE a.project_id=?""", (project_id,)).fetchone()
            jobs = connection.execute("SELECT id FROM jobs WHERE project_id=? AND kind='adaptive_sync' ORDER BY created_at DESC LIMIT 1", (project_id,)).fetchone()
        if active and active["status"] == "APPROVED":
            try:
                approved = self.get_plan(project_id, active["id"])
                dependencies = approved["dependencies"]
                source = processing.get("asset") if processing else None
                # Status reads are observational. A temporary readiness error must
                # not stale an approved pointer; only positively observed changed
                # dependency identities may invalidate it here.
                identity_changed = False
                if source is not None and processing is not None:
                    expected_source = dependencies["source"]
                    identity_changed = (source["id"] != expected_source["asset_id"]
                        or source["sha256"] != expected_source["sha256"]
                        or source["file_size"] != expected_source["file_size"]
                        or processing["generation"] != expected_source["generation"])
                if run is not None:
                    identity_changed = identity_changed or (
                        run["id"] != dependencies["tts_run_id"]
                        or run["translation_revision_id"] != dependencies["translation_revision_id"]
                        or run["revision_fingerprint"] != dependencies["translation_fingerprint"]
                        or run["input_fingerprint"] != dependencies["tts_input_fingerprint"]
                        or run["manifest_artifact_id"] != dependencies["tts_manifest_artifact_id"])
                accepted = accepted_state.get("accepted") if accepted_state else None
                if accepted is not None:
                    identity_changed = identity_changed or (
                        accepted["id"] != dependencies["translation_revision_id"]
                        or not accepted_state.get("run_is_current"))
                if identity_changed:
                    self._stale_active_plan(project_id, active["id"])
                    active = None
            except (SyncError, ArtifactError, KeyError, TypeError):
                # Approval and Render admission still perform full validation.
                # Retain the last known approved plan when status cannot inspect it.
                pass
        return {"readiness": readiness, "current_plan": dict(active) if active else None,
                "latest_job": self.jobs.get_job(jobs["id"], project_id) if jobs else None}

    def _stale_active_plan(self, project_id: str, plan_id: str) -> None:
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE sync_plans SET status='STALE',stale_at=?,lock_version=lock_version+1 WHERE project_id=? AND id=? AND status='APPROVED'", (utc_now(), project_id, plan_id))
            connection.execute("DELETE FROM project_active_sync_plans WHERE project_id=? AND plan_id=?", (project_id, plan_id))
            connection.commit()

    @staticmethod
    def _assert_approval_dependencies_current(connection, project_id: str, dependencies: dict[str, Any],
                                              active_snapshot: dict[str, Any] | None) -> None:
        """Cheap DB identity CAS under BEGIN IMMEDIATE; never hashes files or runs media tools here."""
        source = dependencies["source"]
        current_source = connection.execute("""SELECT ps.media_asset_id,ps.generation,m.sha256,m.file_size,m.status
            FROM project_processing_sources ps LEFT JOIN media_assets m
            ON m.project_id=ps.project_id AND m.id=ps.media_asset_id WHERE ps.project_id=?""", (project_id,)).fetchone()
        translation = connection.execute("""SELECT p.revision_id,p.generation,r.fingerprint,r.status
            FROM project_active_translation_revisions p LEFT JOIN translation_revisions r
            ON r.project_id=p.project_id AND r.id=p.revision_id WHERE p.project_id=?""", (project_id,)).fetchone()
        tts = connection.execute("""SELECT p.active_artifact_id,p.input_fingerprint,r.id,r.status,r.source_asset_id,
            r.translation_revision_id,r.input_fingerprint AS run_fingerprint,r.manifest_artifact_id,
            a.sha256 AS manifest_sha256,a.status AS manifest_status
            FROM stage_pointers p LEFT JOIN tts_runs r ON r.project_id=p.project_id
            AND r.manifest_artifact_id=p.active_artifact_id LEFT JOIN artifacts a
            ON a.project_id=r.project_id AND a.id=r.manifest_artifact_id
            WHERE p.project_id=? AND p.stage='tts'""", (project_id,)).fetchone()
        active = connection.execute("SELECT plan_id,generation,lock_version FROM project_active_sync_plans WHERE project_id=?",
                                    (project_id,)).fetchone()
        active_current = dict(active) if active else None
        if active_current != active_snapshot:
            raise SyncError("sync_plan_revision_conflict")
        if (not current_source or current_source["media_asset_id"] != source["asset_id"]
                or current_source["generation"] != source["generation"]
                or current_source["sha256"] != source["sha256"]
                or current_source["file_size"] != source["file_size"] or current_source["status"] != "READY"):
            raise SyncError("sync_plan_stale")
        if (not translation or translation["revision_id"] != dependencies["translation_revision_id"]
                or translation["generation"] != dependencies["translation_generation"]
                or translation["fingerprint"] != dependencies["translation_fingerprint"]
                or translation["status"] != "ACCEPTED"):
            raise SyncError("sync_plan_stale")
        if (not tts or tts["id"] != dependencies["tts_run_id"] or tts["status"] != "READY"
                or tts["source_asset_id"] != source["asset_id"]
                or tts["translation_revision_id"] != dependencies["translation_revision_id"]
                or tts["input_fingerprint"] != dependencies["tts_input_fingerprint"]
                or tts["run_fingerprint"] != dependencies["tts_input_fingerprint"]
                or tts["manifest_artifact_id"] != dependencies["tts_manifest_artifact_id"]
                or tts["active_artifact_id"] != dependencies["tts_manifest_artifact_id"]
                or tts["manifest_sha256"] != dependencies["tts_manifest_sha256"]
                or tts["manifest_status"] != "READY"):
            raise SyncError("sync_plan_stale")

    def plans(self, project_id: str) -> list[dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute("SELECT id,producer_job_id AS job_id,status,plan_generation,plan_sha256,conflict_count,created_at,approved_at,stale_at FROM sync_plans WHERE project_id=? ORDER BY plan_generation DESC LIMIT 100", (project_id,)).fetchall()
        return [dict(row) for row in rows]

    def get_plan(self, project_id: str, plan_id: str) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT * FROM sync_plans WHERE project_id=? AND id=?", (project_id, plan_id)).fetchone()
        if row is None:
            raise SyncError("sync_plan_not_found")
        value = dict(row)
        value["plan"] = json.loads(value.pop("plan_json"))
        value["dependencies"] = json.loads(value.pop("dependencies_json"))
        value["policy"] = json.loads(value.pop("policy_json"))
        return value

    def approve(self, project_id: str, plan_id: str, expected_lock_version: int, idempotency_key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(idempotency_key)
        digest = _digest({"project_id": project_id, "plan_id": plan_id, "expected_lock_version": expected_lock_version})
        scope = f"sync:approve:{project_id}:{plan_id}"
        with closing(self.database.connect()) as connection:
            previous = connection.execute("SELECT request_digest FROM idempotency_records WHERE scope=? AND idempotency_key=?", (scope, idempotency_key)).fetchone()
        if previous:
            if previous["request_digest"] != digest:
                raise SyncError("idempotency_key_reused")
            return self.get_plan(project_id, plan_id)
        plan = self.get_plan(project_id, plan_id)
        if plan["status"] not in {"DRAFT", "APPROVED"} or plan["conflict_count"]:
            raise SyncError("sync_plan_not_approvable")
        with closing(self.database.connect()) as connection:
            active_row = connection.execute("SELECT plan_id,generation,lock_version FROM project_active_sync_plans WHERE project_id=?",
                                            (project_id,)).fetchone()
        active_snapshot = dict(active_row) if active_row else None
        inputs = self._current_inputs(project_id)
        current = {"source": inputs["source"], "translation_revision_id": inputs["run"]["translation_revision_id"],
                   "translation_fingerprint": inputs["run"]["revision_fingerprint"],
                   "translation_generation": inputs["revision_generation"], "tts_run_id": inputs["run"]["id"],
                   "tts_input_fingerprint": inputs["run"]["input_fingerprint"],
                   "tts_manifest_artifact_id": inputs["manifest"]["id"], "tts_manifest_sha256": inputs["manifest"]["sha256"]}
        if _canonical(current) != _canonical(plan["dependencies"]):
            raise SyncError("sync_plan_stale")
        for unit in plan["plan"]["units"]:
            try:
                self.artifacts.verify_ready(unit["audio_artifact_id"], project_id)
            except ArtifactError as exc:
                raise SyncError("sync_audio_artifact_corrupt") from exc
        stamp = utc_now()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute("SELECT status,lock_version FROM sync_plans WHERE project_id=? AND id=?", (project_id, plan_id)).fetchone()
                if not existing or existing["lock_version"] != expected_lock_version or existing["status"] not in {"DRAFT", "APPROVED"}:
                    raise SyncError("sync_plan_revision_conflict")
                self._assert_approval_dependencies_current(connection, project_id, plan["dependencies"], active_snapshot)
                connection.execute("UPDATE sync_plans SET status='STALE',stale_at=?,lock_version=lock_version+1 WHERE project_id=? AND status='APPROVED' AND id<>?", (stamp, project_id, plan_id))
                connection.execute("UPDATE sync_plans SET status='APPROVED',approved_at=COALESCE(approved_at,?),stale_at=NULL,lock_version=lock_version+1 WHERE project_id=? AND id=? AND lock_version=?", (stamp, project_id, plan_id, expected_lock_version))
                connection.execute("INSERT INTO idempotency_records(scope,idempotency_key,request_digest,project_id,response_json,created_at) VALUES(?,?,?,?,?,?)",
                    (scope, idempotency_key, digest, project_id, _canonical({"plan_id": plan_id}), stamp))
                active = connection.execute("SELECT generation,lock_version FROM project_active_sync_plans WHERE project_id=?", (project_id,)).fetchone()
                if active:
                    connection.execute("UPDATE project_active_sync_plans SET plan_id=?,generation=generation+1,lock_version=lock_version+1,updated_at=? WHERE project_id=? AND lock_version=?", (plan_id, stamp, project_id, active["lock_version"]))
                else:
                    connection.execute("INSERT INTO project_active_sync_plans(project_id,plan_id,generation,updated_at) VALUES(?,?,1,?)", (project_id, plan_id, stamp))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return self.get_plan(project_id, plan_id)

    def open_audio(self, project_id: str, plan_id: str, unit_id: str):
        plan = self.get_plan(project_id, plan_id)
        unit = next((item for item in plan["plan"]["units"] if item["unit_id"] == unit_id), None)
        if unit is None:
            raise SyncError("sync_unit_not_found")
        artifact = self.artifacts.verify_ready(unit["audio_artifact_id"], project_id)
        path = self.artifacts._path(artifact["managed_relative_path"])
        handle = path.open("rb")
        return handle, artifact["file_size"], artifact["sha256"], "audio/wav"


class SyncWorker:
    def __init__(self, service: SyncService):
        self.service, self.database, self.jobs, self.artifacts = service, service.database, service.jobs, service.artifacts
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.active_lock = threading.Lock()
        self.active_job_id: str | None = None

    def start(self):
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="autodub-sync", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        with self.active_lock:
            job_id = self.active_job_id
        if job_id:
            try:
                self.jobs.request_cancel(job_id, f"sync-shutdown-{uuid.uuid4().hex}")
            except JobConflict:
                pass
        if self.thread:
            self.thread.join(timeout=35)

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                if self.run_once():
                    continue
            except (sqlite3.Error, JobConflict):
                pass
            self.stop_event.wait(0.25)

    def _cancelled(self, job_id):
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        return self.stop_event.is_set() or not row or row["status"] != "RUNNING"

    def run_once(self):
        if self.stop_event.is_set():
            return False
        job = self.jobs.claim_next_job("adaptive_sync")
        if not job:
            return False
        with self.active_lock:
            self.active_job_id = job["id"]
        try:
            self._process(job)
        finally:
            with self.active_lock:
                self.active_job_id = None
        return True

    def _process(self, job):
        job_id, attempt_id = job["id"], job["attempt"]["id"]
        try:
            with closing(self.database.connect()) as connection:
                snapshot = json.loads(connection.execute("SELECT input_snapshot FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
            inputs = self.service._current_inputs(job["project_id"])
            policy = SyncPolicy(**snapshot["policy"])
            policy.validate()
            deps = _dependency_identity(inputs)
            if _canonical(deps) != _canonical(snapshot["dependencies"]):
                raise SyncError("sync_inputs_stale")
            source_duration = inputs["source"]["duration_us"]
            tts_speed = int(round(inputs["run"]["config"]["speed"] * 100))
            units = []
            for value in inputs["units"]:
                units.append(SyncUnitInput(value["unit_id"], value["logical_unit_key"], value["position"],
                    value["start_us"], value["end_us"], value["artifact"]["duration_us"], value["raw_duration_us"],
                    tts_speed, tuple(value["source_segment_ids"])))
            self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "plan_units", "completed_units": 0,
                                                                     "total_units": len(units), "fraction": 0})
            planned = plan_units(units, source_duration, policy, snapshot.get("overrides"))
            conflicts = [plan for plan in planned if plan.action == "CONFLICT"]
            time_map = build_time_map(source_duration, planned, units)
            unit_values = []
            for index, (value, domain_unit, plan) in enumerate(zip(inputs["units"], units, planned)):
                if self._cancelled(job_id):
                    raise SyncError("job_cancelled")
                duration = domain_unit.source_end_us - domain_unit.source_start_us
                gap_available = min(policy.max_gap_usage_us, max(0, (units[index + 1].source_start_us if index + 1 < len(units) else source_duration) - domain_unit.source_end_us))
                selected_rate = plan.audio_rate_centi
                selected_extended = plan.extended
                if selected_rate == tts_speed:
                    artifact = self.artifacts.verify_ready(value["artifact_id"], job["project_id"])
                else:
                    artifact = self._materialize(job, attempt_id, value, selected_rate)
                metadata = artifact["verification_metadata"]
                actual_duration = (int(metadata["sample_count"]) * 1_000_000 + int(metadata["sample_rate"]) - 1) // int(metadata["sample_rate"])
                if plan.action == "AUDIO_TEMPO_ONLY" and not plan.manual_override:
                    audio_max = max(policy.normal_max_audio_rate_centi, tts_speed)
                    if policy.extended_limits_enabled:
                        audio_max = max(audio_max, policy.extended_max_audio_rate_centi)
                    while actual_duration > duration + gap_available and selected_rate + policy.audio_rate_step_centi <= audio_max:
                        selected_rate += policy.audio_rate_step_centi
                        selected_extended = selected_rate > policy.normal_max_audio_rate_centi
                        artifact = self._materialize(job, attempt_id, value, selected_rate)
                        metadata = artifact["verification_metadata"]
                        actual_duration = (int(metadata["sample_count"]) * 1_000_000 + int(metadata["sample_rate"]) - 1) // int(metadata["sample_rate"])
                requested_video = snapshot.get("overrides", {}).get(domain_unit.unit_id, {}).get("video_rate_centi")
                video_duration = plan.video_duration_us if plan.manual_override and requested_video is not None else max(duration, actual_duration - gap_available)
                video_rate = __import__("fractions").Fraction(duration, video_duration)
                minimum = policy.extended_min_video_rate_centi if selected_extended else policy.normal_min_video_rate_centi
                if not policy.allow_video_slowdown:
                    minimum = 100
                if plan.action == "CONFLICT":
                    video_duration, video_rate = duration, __import__("fractions").Fraction(1)
                    action, code = "CONFLICT", plan.conflict_code
                elif video_rate < __import__("fractions").Fraction(minimum, 100):
                    conflicts.append(plan)
                    action = "CONFLICT"
                    code = "VIDEO_RATE_LIMIT"
                    video_duration = duration
                    video_rate = __import__("fractions").Fraction(1)
                else:
                    code = None
                    if selected_rate == tts_speed and video_duration == duration:
                        action = "KEEP_ORIGINAL" if actual_duration <= duration else "USE_GAP"
                    elif selected_rate == tts_speed:
                        action = "VIDEO_SLOWDOWN_ONLY"
                    elif video_duration == duration:
                        action = "AUDIO_TEMPO_ONLY"
                    else:
                        action = "BALANCED_AUDIO_VIDEO"
                actual_plan = SyncUnitPlan(plan.unit_id, plan.position, action, selected_rate,
                    video_rate if video_rate <= 1 else __import__("fractions").Fraction(1), video_duration,
                    actual_duration, min(gap_available, max(0, actual_duration + plan.manual_offset_us - video_duration)), selected_extended, code,
                    plan.manual_offset_us, plan.manual_override)
                unit_values.append({"unit_id": domain_unit.unit_id, "logical_unit_key": domain_unit.logical_unit_key,
                    "position": domain_unit.position, "source_segment_ids": list(domain_unit.source_segment_ids),
                    "source_start_us": domain_unit.source_start_us, "source_end_us": domain_unit.source_end_us,
                    "translation_revision_id": inputs["run"]["translation_revision_id"],
                    "raw_artifact_id": value["raw_artifact_id"], "raw_sha256": self.artifacts.verify_ready(value["raw_artifact_id"], job["project_id"])["sha256"],
                    "audio_artifact_id": artifact["id"], "audio_sha256": artifact["sha256"],
                    "sample_count": metadata["sample_count"], "sample_rate": metadata["sample_rate"],
                    "audio_duration_us": actual_duration, "audio_rate_centi": selected_rate,
                    "video_rate_numerator": actual_plan.video_rate.numerator,
                    "video_rate_denominator": actual_plan.video_rate.denominator,
                    "video_duration_us": video_duration, "gap_used_us": actual_plan.gap_used_us,
                    "action": action, "extended": selected_extended, "conflict_code": code})
                unit_values[-1]["manual_offset_us"] = plan.manual_offset_us
                unit_values[-1]["manual_override"] = plan.manual_override
                self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "process_audio", "completed_units": index + 1,
                    "total_units": len(units), "fraction": (index + 1) / len(units)})
            actual_plans = tuple(SyncUnitPlan(p["unit_id"], p["position"], p["action"], p["audio_rate_centi"],
                __import__("fractions").Fraction(p["video_rate_numerator"], p["video_rate_denominator"]),
                p["video_duration_us"], p["audio_duration_us"], p["gap_used_us"], p["extended"], p["conflict_code"],
                p["manual_offset_us"], p["manual_override"]) for p in unit_values)
            placements = ()
            for _attempt in range(len(units) + 1):
                time_map = build_time_map(source_duration, actual_plans, units)
                placeable_ids = {p.unit_id for p in actual_plans if p.action != "CONFLICT"}
                placeable_units = tuple(unit for unit in units if unit.unit_id in placeable_ids)
                placeable_plans = tuple(plan for plan in actual_plans if plan.unit_id in placeable_ids)
                try:
                    placements = time_map.place_narration(placeable_units, placeable_plans,
                        {p["unit_id"]: p["sample_count"] for p in unit_values if p["unit_id"] in placeable_ids},
                        sample_rate=48000, policy=policy)
                    break
                except SyncInputError as exc:
                    failing_id = exc.unit_id
                    affected = {failing_id} if failing_id else placeable_ids
                    updated = []
                    for old in actual_plans:
                        if old.unit_id not in affected:
                            updated.append(old)
                            continue
                        domain_unit = next(item for item in units if item.unit_id == old.unit_id)
                        duration = domain_unit.source_end_us - domain_unit.source_start_us
                        updated.append(SyncUnitPlan(old.unit_id, old.position, "CONFLICT", old.audio_rate_centi,
                            __import__("fractions").Fraction(1), duration, old.audio_duration_us, 0,
                            old.extended, exc.code, old.manual_offset_us, old.manual_override))
                        row = next(item for item in unit_values if item["unit_id"] == old.unit_id)
                        row.update({"action": "CONFLICT", "conflict_code": exc.code, "video_duration_us": duration,
                                    "video_rate_numerator": 1, "video_rate_denominator": 1, "gap_used_us": 0})
                    actual_plans = tuple(updated)
            else:
                raise SyncError("narration_placement_unresolved")
            time_map = build_time_map(source_duration, actual_plans, units)
            by_placement = {p.unit_id: p for p in placements}
            for value in unit_values:
                placement = by_placement.get(value["unit_id"])
                if placement:
                    value["output_start_sample"] = placement.start_sample
                    value["output_end_sample"] = placement.end_sample
                    value["output_onset_us_numerator"] = placement.output_onset_us.numerator
                    value["output_onset_us_denominator"] = placement.output_onset_us.denominator
                else:
                    value["output_start_sample"] = None
                    value["output_end_sample"] = None
                    value["output_onset_us_numerator"] = None
                    value["output_onset_us_denominator"] = None
            plan_json = {"schema_version": 1, "kind": "adaptive_sync_plan", "project_id": job["project_id"],
                "algorithm": "adaptive_balanced", "algorithm_version": 1, "source": inputs["source"],
                "translation_revision_id": inputs["run"]["translation_revision_id"],
                "translation_fingerprint": inputs["run"]["revision_fingerprint"],
                "tts_run_id": inputs["run"]["id"], "tts_manifest_artifact_id": inputs["manifest"]["id"],
                "tts_manifest_sha256": inputs["manifest"]["sha256"], "policy": json.loads(policy.canonical_json()),
                "units": unit_values, "time_map": [{"interval_id": i.interval_id,
                    "source_start_us": i.source_start_us, "source_end_us": i.source_end_us,
                    "output_start_us": i.output_start_us, "output_end_us": i.output_end_us,
                    "kind": i.kind, "unit_id": i.unit_id,
                    "video_rate_numerator": i.video_rate.numerator,
                    "video_rate_denominator": i.video_rate.denominator} for i in time_map.intervals],
                "source_duration_us": time_map.source_duration_us, "output_duration_us": time_map.output_duration_us,
                "total_extension_us": time_map.output_duration_us - time_map.source_duration_us,
                "conflict_count": sum(row["action"] == "CONFLICT" for row in unit_values),
                "conflicts": [{"unit_id": row["unit_id"], "code": row["conflict_code"]} for row in unit_values if row["action"] == "CONFLICT"],
                "approved": False, "provenance": {"job_id": job_id, "created_at": utc_now()}}
            if self._cancelled(job_id):
                raise SyncError("job_cancelled")
            live = self.service._current_inputs(job["project_id"])
            if live["run"]["id"] != inputs["run"]["id"] or live["manifest"]["sha256"] != inputs["manifest"]["sha256"] or live["source"]["sha256"] != inputs["source"]["sha256"]:
                raise SyncError("sync_inputs_stale")
            content_fp = _digest(plan_json)
            plan_id = str(uuid.uuid4())
            scratch_root = self.artifacts._ensure_directory(PurePosixPath("scratch"))
            with tempfile.TemporaryDirectory(prefix="sync-manifest-", dir=scratch_root) as folder:
                path = Path(folder) / "manifest.json"
                path.write_text(_canonical(plan_json), encoding="utf-8")
                published = self.artifacts.publish(project_id=job["project_id"], job_id=job_id, attempt_id=attempt_id,
                    kind="sync_plan_manifest", input_fingerprint=job["input_fingerprint"], content_fingerprint=content_fp,
                    fingerprint_version=1, source=path.read_bytes(), ready_hook=self._persist_plan_hook(job, plan_id,
                        inputs, policy, plan_json, content_fp, plan_json["conflict_count"]))
            evidence = self.artifacts.completion_evidence(job_id, attempt_id, [published["id"]])
            self.jobs.complete_attempt(job_id, attempt_id, evidence)
        except (SyncError, SyncInputError, ArtifactError, JobConflict, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            code = getattr(exc, "code", "sync_worker_failed")
            self.jobs.fail_attempt(job_id, attempt_id, code, retryable=code in {"ffmpeg_timeout", "sync_worker_failed"})

    def _persist_plan_hook(self, job, plan_id, inputs, policy, plan_json, digest, conflict_count):
        def persist(connection, artifact_id):
            generation = connection.execute("SELECT COALESCE(MAX(plan_generation),0)+1 FROM sync_plans WHERE project_id=?", (job["project_id"],)).fetchone()[0]
            connection.execute("""INSERT INTO sync_plans(id,project_id,producer_job_id,plan_generation,status,source_asset_id,
                source_sha256,source_generation,translation_revision_id,translation_fingerprint,tts_run_id,tts_manifest_artifact_id,
                policy_json,dependencies_json,plan_json,plan_sha256,conflict_count,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (plan_id, job["project_id"], job["id"], generation,
                "CONFLICT" if conflict_count else "DRAFT", inputs["source"]["asset_id"], inputs["source"]["sha256"],
                inputs["source"]["generation"], inputs["run"]["translation_revision_id"], inputs["run"]["revision_fingerprint"],
                inputs["run"]["id"], inputs["manifest"]["id"], policy.canonical_json(),
                _canonical({"source": inputs["source"], "translation_revision_id": inputs["run"]["translation_revision_id"],
                    "translation_fingerprint": inputs["run"]["revision_fingerprint"], "translation_generation": inputs["revision_generation"],
                    "tts_run_id": inputs["run"]["id"], "tts_input_fingerprint": inputs["run"]["input_fingerprint"],
                    "tts_manifest_artifact_id": inputs["manifest"]["id"], "tts_manifest_sha256": inputs["manifest"]["sha256"]}),
                _canonical(plan_json), digest, conflict_count, utc_now()))
        return persist

    def _materialize(self, job, attempt_id, unit, rate_centi):
        raw = self.artifacts.verify_ready(unit["raw_artifact_id"], job["project_id"])
        raw_sha = raw["sha256"]
        processor_version = self.service.tts._tempo_identity({"speed": rate_centi / 100})
        content_fp = _digest({"schema": 1, "raw_artifact_id": raw["id"], "raw_sha256": raw_sha,
                              "absolute_rate_centi": rate_centi, "processor": processor_version,
                              "format": "pcm_s16le_48000_mono"})
        with closing(self.database.connect()) as connection:
            cached = connection.execute("SELECT id FROM artifacts WHERE project_id=? AND kind='sync_audio' AND content_fingerprint=? AND status='READY' ORDER BY published_at DESC LIMIT 1", (job["project_id"], content_fp)).fetchall()
        for row in cached:
            try:
                return self.artifacts.verify_ready(row["id"], job["project_id"])
            except ArtifactError:
                continue
        ffmpeg = self.service.wav_validator.ffmpeg
        if not ffmpeg:
            raise SyncError("tts_media_tools_unavailable")
        source = self.artifacts._path(raw["managed_relative_path"])
        scratch = self.artifacts._ensure_directory(PurePosixPath(f"scratch/sync-{job['id']}"))
        target = scratch / f"tempo-{uuid.uuid4().hex}.wav"
        try:
            process = subprocess.Popen([ffmpeg, "-nostdin", "-v", "error", "-n", "-i", str(source), "-af",
                f"atempo={rate_centi / 100:.2f}", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "1", str(target)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 300
            while process.poll() is None:
                if self._cancelled(job["id"]) or time.monotonic() >= deadline:
                    process.kill()
                    raise SyncError("job_cancelled" if self._cancelled(job["id"]) else "ffmpeg_timeout")
                time.sleep(0.05)
            if process.returncode:
                raise SyncError("tempo_processing_failed")
            with target.open("rb") as audio:
                return self.artifacts.publish(project_id=job["project_id"], job_id=job["id"], attempt_id=attempt_id,
                    kind="sync_audio", input_fingerprint=job["input_fingerprint"], content_fingerprint=content_fp,
                    fingerprint_version=1, source=audio, validator_cancelled=lambda: self._cancelled(job["id"]))
        finally:
            target.unlink(missing_ok=True)
