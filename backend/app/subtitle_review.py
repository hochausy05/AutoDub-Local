"""Persistent, dependency-bound subtitle review revisions.

Manual Fixed masks are a first-class path and require no OCR runtime. Every edit
creates an immutable revision; draft and approved pointers use compare-and-swap.
"""

from __future__ import annotations

from dataclasses import asdict, replace
import hashlib
import json
import sqlite3
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import closing
from typing import Any
from pathlib import Path, PurePosixPath

from app.artifacts import ArtifactError, ArtifactPublicationService
from app.database import Database, utc_now
from app.jobs import IdempotencyConflict, JobConflict, JobInputError, JobService
from app.render_core import RenderInputValidator, probe_media
from app.render_errors import RenderError
from app.render_subtitles import (NormalizedRect, SubtitleMaskInterval,
                                  SubtitleRegionEvent, SubtitleRegionPlan,
                                  SubtitleAnchor, subtitle_container_polygon)
from app.subtitle_analysis import (OcrObservation, SourceTranscriptSegment,
    calibrate_fixed_region, classify_and_track_observations,
    observation_cache_fingerprint)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _plan_from_json(raw: str | dict[str, Any]) -> SubtitleRegionPlan:
    value = json.loads(raw) if isinstance(raw, str) else raw
    value.pop("plan_sha256", None)
    value["events"] = tuple(SubtitleRegionEvent(**{**event,
        "polygon": tuple(tuple(point) for point in event["polygon"]),
        "source_segment_ids": tuple(event["source_segment_ids"]),
        "translation_unit_ids": tuple(event["translation_unit_ids"])}) for event in value.get("events", []))
    value["manual_mask_intervals"] = tuple(SubtitleMaskInterval(**{**mask,
        "polygon": tuple(tuple(point) for point in mask["polygon"])})
        for mask in value.get("manual_mask_intervals", []))
    anchor = value.get("anchor")
    if anchor:
        value["anchor"] = SubtitleAnchor(**anchor)
    roi = value.get("search_roi")
    if roi:
        value["search_roi"] = NormalizedRect(**roi)
    value["calibration_metadata"] = tuple(tuple(item) for item in value.get("calibration_metadata", []))
    return SubtitleRegionPlan(**value)


class SubtitleReviewService:
    def __init__(self, database: Database, jobs: JobService, validator: RenderInputValidator):
        self.database, self.jobs, self.validator = database, jobs, validator

    def _context(self, project_id: str, sync_plan_id: str) -> tuple[Any, dict[str, Any]]:
        plan = self.validator.prepare(project_id, sync_plan_id)
        # Resolve the source transcript through the accepted translation run without coupling
        # subtitle identity to translated text or TTS output.
        with closing(self.database.connect()) as connection:
            transcript = connection.execute("""SELECT t.transcript_revision_id,p.revision_id AS active_revision_id,
                    p.generation AS transcript_generation
                FROM translation_revisions tr
                JOIN translation_runs t ON t.project_id=tr.project_id AND t.id=tr.run_id
                JOIN transcript_revisions sr ON sr.project_id=t.project_id AND sr.id=t.transcript_revision_id
                LEFT JOIN project_active_transcript_revisions p ON p.project_id=tr.project_id
                WHERE tr.project_id=? AND tr.id=?""", (project_id, plan.translation_revision_id)).fetchone()
            if (not transcript or transcript["active_revision_id"] != transcript["transcript_revision_id"]
                    or not transcript["transcript_generation"]):
                raise RenderError("subtitle_transcript_stale")
            segments = [dict(row) for row in connection.execute("""SELECT row_id,stable_segment_key,position,text,start_us,end_us
                FROM revision_segments WHERE project_id=? AND revision_id=? ORDER BY position""",
                (project_id, transcript["transcript_revision_id"]))]
        transcript_fp = hashlib.sha256(_canonical(segments).encode("utf-8")).hexdigest()
        source_probe = probe_media(plan.source_path)
        width, height = source_probe["video_width"], source_probe["video_height"]
        if source_probe["rotation"] % 180:
            width, height = height, width
        deps = {"source_asset_id": self._source_asset_id(project_id), "source_sha256": plan.source_sha256,
                "source_generation": plan.source_generation,
                "transcript_revision_id": transcript["transcript_revision_id"],
                "transcript_fingerprint": transcript_fp,
                "transcript_generation": transcript["transcript_generation"],
                "sync_plan_id": plan.sync_plan_id, "sync_plan_sha256": plan.sync_plan_sha256,
                "source_duration_us": plan.time_map.source_duration_us,
                "display_width": width, "display_height": height}
        return plan, deps

    def _source_asset_id(self, project_id: str) -> str:
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT media_asset_id FROM project_processing_sources WHERE project_id=?", (project_id,)).fetchone()
        if row is None:
            raise RenderError("subtitle_source_stale")
        return row["media_asset_id"]

    @staticmethod
    def _deps(row) -> dict[str, Any]:
        return {key: row[key] for key in ("source_asset_id", "source_sha256", "source_generation",
            "transcript_revision_id", "transcript_fingerprint", "transcript_generation",
            "sync_plan_id", "sync_plan_sha256")}

    @staticmethod
    def _check_expected_deps(connection: sqlite3.Connection, project_id: str, deps: dict[str, Any]) -> None:
        source = connection.execute("""SELECT ps.media_asset_id,ps.generation,m.sha256
            FROM project_processing_sources ps JOIN media_assets m ON m.project_id=ps.project_id AND m.id=ps.media_asset_id
            WHERE ps.project_id=? AND m.status='READY'""", (project_id,)).fetchone()
        transcript = connection.execute("""SELECT p.revision_id,p.generation FROM project_active_transcript_revisions p
            WHERE p.project_id=?""", (project_id,)).fetchone()
        active_plan = connection.execute("""SELECT a.plan_id,p.plan_sha256,p.status FROM project_active_sync_plans a
            JOIN sync_plans p ON p.project_id=a.project_id AND p.id=a.plan_id WHERE a.project_id=?""", (project_id,)).fetchone()
        if (not source or source["media_asset_id"] != deps["source_asset_id"]
                or source["sha256"] != deps["source_sha256"] or source["generation"] != deps["source_generation"]
                or not transcript or transcript["revision_id"] != deps["transcript_revision_id"]
                or transcript["generation"] != deps["transcript_generation"]
                or not active_plan or active_plan["plan_id"] != deps["sync_plan_id"]
                or active_plan["plan_sha256"] != deps["sync_plan_sha256"] or active_plan["status"] != "APPROVED"):
            raise RenderError("subtitle_review_dependencies_stale")

    def save_manual_fixed(self, project_id: str, *, sync_plan_id: str, rectangle: NormalizedRect,
                          intervals: list[tuple[int, int]], expected_lock_version: int,
                          idempotency_key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(idempotency_key)
        if type(expected_lock_version) is not int or expected_lock_version < 0:
            raise RenderError("subtitle_review_revision_conflict")
        plan, deps = self._context(project_id, sync_plan_id)
        if not intervals:
            intervals = [(0, deps["source_duration_us"])]
        normalized_intervals = []
        previous_end = -1
        for start, end in intervals:
            if type(start) is not int or type(end) is not int or start < 0 or end <= start or end > deps["source_duration_us"] or start < previous_end:
                raise RenderError("subtitle_mask_interval_invalid")
            previous_end = end
            polygon = ((rectangle.left * deps["display_width"], rectangle.top * deps["display_height"]),
                       (rectangle.right * deps["display_width"], rectangle.top * deps["display_height"]),
                       (rectangle.right * deps["display_width"], rectangle.bottom * deps["display_height"]),
                       (rectangle.left * deps["display_width"], rectangle.bottom * deps["display_height"]))
            polygon = subtitle_container_polygon(polygon, deps["display_width"], deps["display_height"])
            normalized_intervals.append(SubtitleMaskInterval(str(uuid.uuid4()), start, end, polygon, "REVIEW_REQUIRED"))
        review_plan = SubtitleRegionPlan(source_sha256=deps["source_sha256"],
            source_display_width=deps["display_width"], source_display_height=deps["display_height"],
            detection_model_id="manual-fixed-region", recognition_model_id="not-used",
            runtime_version="manual-no-ocr", sampling_config="user-confirmed-safe-mask-v1", events=(),
            review_status="REVIEW_REQUIRED", transcript_dependency_fingerprint=deps["transcript_fingerprint"],
            detection_mode="FIXED_REGION", source_asset_id=deps["source_asset_id"],
            detection_provenance="user-confirmed-manual-safe-mask", manual_mask_intervals=tuple(normalized_intervals))
        request_digest = self.jobs._digest({"project_id": project_id, "sync_plan_id": sync_plan_id,
            "rectangle": asdict(rectangle), "intervals": intervals, "expected_lock_version": expected_lock_version})
        scope = f"subtitle_review:manual_fixed:{project_id}"
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                previous = connection.execute("SELECT request_digest,response_json FROM idempotency_records WHERE scope=? AND idempotency_key=?", (scope, idempotency_key)).fetchone()
                if previous:
                    if previous["request_digest"] != request_digest:
                        raise IdempotencyConflict
                    connection.commit()
                    return json.loads(previous["response_json"])
                pointer = connection.execute("SELECT revision_id,lock_version FROM project_subtitle_review_drafts WHERE project_id=?", (project_id,)).fetchone()
                current_version = pointer["lock_version"] if pointer else 0
                if current_version != expected_lock_version:
                    raise RenderError("subtitle_review_revision_conflict")
                self._check_expected_deps(connection, project_id, deps)
                next_no = connection.execute("SELECT COALESCE(MAX(revision_no),0)+1 FROM subtitle_review_revisions WHERE project_id=?", (project_id,)).fetchone()[0]
                revision_id = str(uuid.uuid4())
                payload = json.loads(review_plan.to_json())
                plan_json = _canonical(payload)
                plan_sha = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
                stamp = utc_now()
                connection.execute("""INSERT INTO subtitle_review_revisions(id,project_id,revision_no,parent_revision_id,status,detection_mode,
                    source_asset_id,source_sha256,source_generation,transcript_revision_id,transcript_fingerprint,transcript_generation,
                    sync_plan_id,sync_plan_sha256,plan_json,plan_sha256,created_at) VALUES(?,?,?,?, 'DRAFT','FIXED_REGION',?,?,?,?,?,?,?,?,?,?,?)""",
                    (revision_id, project_id, next_no, pointer["revision_id"] if pointer else None,
                     deps["source_asset_id"], deps["source_sha256"], deps["source_generation"], deps["transcript_revision_id"],
                     deps["transcript_fingerprint"], deps["transcript_generation"], sync_plan_id, deps["sync_plan_sha256"], plan_json, plan_sha, stamp))
                next_version = current_version + 1
                if pointer:
                    changed = connection.execute("UPDATE project_subtitle_review_drafts SET revision_id=?,lock_version=?,updated_at=? WHERE project_id=? AND lock_version=?",
                        (revision_id, next_version, stamp, project_id, expected_lock_version)).rowcount
                    if changed != 1:
                        raise RenderError("subtitle_review_revision_conflict")
                else:
                    connection.execute("INSERT INTO project_subtitle_review_drafts(project_id,revision_id,lock_version,updated_at) VALUES(?,?,?,?)",
                        (project_id, revision_id, next_version, stamp))
                response = {"revision_id": revision_id, "revision_no": next_no, "status": "DRAFT",
                            "lock_version": next_version, "plan_sha256": plan_sha, "plan": payload}
                connection.execute("INSERT INTO idempotency_records(scope,idempotency_key,request_digest,project_id,response_json,created_at) VALUES(?,?,?,?,?,?)",
                    (scope, idempotency_key, request_digest, project_id, json.dumps(response, ensure_ascii=False), stamp))
                connection.commit()
                return response
            except BaseException:
                connection.rollback()
                raise

    def create_dynamic_draft(self, project_id: str, *, sync_plan_id: str, preparation_job_id: str,
                             expected_lock_version: int, idempotency_key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(idempotency_key)
        if type(expected_lock_version) is not int or expected_lock_version < 0:
            raise RenderError("subtitle_review_revision_conflict")
        plan, deps = self._context(project_id, sync_plan_id)
        with closing(self.database.connect()) as connection:
            job = connection.execute("SELECT kind,status,input_snapshot FROM jobs WHERE id=? AND project_id=?",
                (preparation_job_id, project_id)).fetchone()
            payload = None
            if job and job["kind"] == "subtitle_prepare" and job["status"] == "READY":
                snapshot = json.loads(job["input_snapshot"])
                cache = connection.execute("SELECT observations_json FROM subtitle_observation_cache WHERE fingerprint=? AND project_id=?",
                    (snapshot.get("cache_fingerprint"), project_id)).fetchone()
                payload = json.loads(cache["observations_json"]) if cache else None
        if (not job or not payload or snapshot.get("detection_mode") != "DYNAMIC_REGION"
                or snapshot.get("sync_plan_id") != sync_plan_id
                or payload.get("source_sha256") != deps["source_sha256"]):
            raise RenderError("subtitle_preparation_result_stale")
        observations = tuple(OcrObservation(**{**item, "polygon": tuple(tuple(point) for point in item["polygon"])})
            for item in payload.get("observations", []))
        transcript = self._source_segments(project_id, deps["transcript_revision_id"], plan.tts_manifest_artifact_id)
        result, _groups = classify_and_track_observations(observations=observations,
            source_sha256=deps["source_sha256"], display_width=deps["display_width"], display_height=deps["display_height"],
            detector_model_id=payload["detector_model_id"], recognizer_model_id=payload["recognizer_model_id"],
            runtime_version=payload["runtime_version"], sampling_config=payload["sampling_config"],
            transcript_segments=tuple(transcript), transcript_dependency_fingerprint=deps["transcript_fingerprint"])
        if not result.events:
            raise RenderError("subtitle_dynamic_candidates_not_found")
        draft_plan = replace(result, events=tuple(replace(event,
            polygon=subtitle_container_polygon(event.polygon, deps["display_width"], deps["display_height"]),
            review_status="REVIEW_REQUIRED") for event in result.events),
            review_status="REVIEW_REQUIRED", detection_provenance="tracked-observations-review-required")
        request_digest = self.jobs._digest({"project_id": project_id, "sync_plan_id": sync_plan_id,
            "preparation_job_id": preparation_job_id, "expected_lock_version": expected_lock_version})
        scope = f"subtitle_review:dynamic_draft:{project_id}"
        return self._write_draft_revision(project_id, sync_plan_id, deps, draft_plan, expected_lock_version,
            idempotency_key, request_digest, scope, "DYNAMIC_REGION")

    def save_dynamic_decisions(self, project_id: str, *, sync_plan_id: str, expected_revision_id: str,
                               expected_lock_version: int, decisions: list[dict[str, Any]],
                               idempotency_key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(idempotency_key)
        with closing(self.database.connect()) as connection:
            pointer = connection.execute("""SELECT d.revision_id,d.lock_version,r.* FROM project_subtitle_review_drafts d
                JOIN subtitle_review_revisions r ON r.project_id=d.project_id AND r.id=d.revision_id WHERE d.project_id=?""", (project_id,)).fetchone()
        if (not pointer or pointer["revision_id"] != expected_revision_id or pointer["lock_version"] != expected_lock_version
                or pointer["status"] != "DRAFT" or pointer["detection_mode"] != "DYNAMIC_REGION"
                or pointer["sync_plan_id"] != sync_plan_id):
            raise RenderError("subtitle_review_revision_conflict")
        original = _plan_from_json(pointer["plan_json"])
        event_map = {event.event_id: event for event in original.events}
        if len(decisions) != len(event_map) or {item.get("event_id") for item in decisions} != set(event_map):
            raise RenderError("subtitle_dynamic_decisions_incomplete")
        decision_meta = []
        accepted = []
        for item in decisions:
            event = event_map[item["event_id"]]
            choice = item.get("decision")
            if choice not in {"ACCEPT", "REJECT"}:
                raise RenderError("subtitle_dynamic_decision_invalid")
            decision_meta.append((f"review_decision:{event.event_id}", choice))
            if choice == "REJECT":
                accepted.append(replace(event, review_status="UNSUPPORTED"))
                continue
            polygon = event.polygon
            if "polygon" in item:
                polygon = tuple(tuple(float(coord) for coord in point) for point in item["polygon"])
            unit_ids = tuple(item.get("translation_unit_ids", event.translation_unit_ids))
            if not unit_ids or len(set(unit_ids)) != len(unit_ids):
                raise RenderError("subtitle_dynamic_mapping_required")
            accepted.append(replace(event, polygon=polygon, translation_unit_ids=unit_ids,
                temporal_status="FRAME_VERIFIED", review_status="REVIEW_REQUIRED"))
        if not accepted:
            raise RenderError("subtitle_dynamic_no_accepted_regions")
        # Every candidate decision is persisted with this immutable plan revision.
        edited = replace(original, events=tuple(accepted), review_status="REVIEW_REQUIRED",
            calibration_metadata=tuple(sorted(decision_meta)), detection_provenance="user-reviewed-dynamic-groups")
        _plan, deps = self._context(project_id, sync_plan_id)
        if self._deps(pointer) != {key: deps[key] for key in self._deps(pointer)}:
            raise RenderError("subtitle_review_dependencies_stale")
        request_digest = self.jobs._digest({"project_id": project_id, "sync_plan_id": sync_plan_id,
            "expected_revision_id": expected_revision_id, "expected_lock_version": expected_lock_version,
            "decisions": decisions})
        return self._write_draft_revision(project_id, sync_plan_id, deps, edited, expected_lock_version,
            idempotency_key, request_digest, f"subtitle_review:dynamic_decisions:{project_id}", "DYNAMIC_REGION",
            expected_revision_id=expected_revision_id)

    def _write_draft_revision(self, project_id: str, sync_plan_id: str, deps: dict[str, Any], plan: SubtitleRegionPlan,
                              expected_lock_version: int, idempotency_key: str, request_digest: str, scope: str,
                              detection_mode: str, *, expected_revision_id: str | None = None) -> dict[str, Any]:
        payload = json.loads(plan.to_json())
        plan_json = _canonical(payload)
        plan_sha = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                prior = connection.execute("SELECT request_digest,response_json FROM idempotency_records WHERE scope=? AND idempotency_key=?", (scope, idempotency_key)).fetchone()
                if prior:
                    if prior["request_digest"] != request_digest: raise IdempotencyConflict
                    connection.commit(); return json.loads(prior["response_json"])
                pointer = connection.execute("SELECT revision_id,lock_version FROM project_subtitle_review_drafts WHERE project_id=?", (project_id,)).fetchone()
                version = pointer["lock_version"] if pointer else 0
                if version != expected_lock_version or (expected_revision_id and (not pointer or pointer["revision_id"] != expected_revision_id)):
                    raise RenderError("subtitle_review_revision_conflict")
                self._check_expected_deps(connection, project_id, deps)
                number = connection.execute("SELECT COALESCE(MAX(revision_no),0)+1 FROM subtitle_review_revisions WHERE project_id=?", (project_id,)).fetchone()[0]
                revision_id, stamp = str(uuid.uuid4()), utc_now()
                connection.execute("""INSERT INTO subtitle_review_revisions(id,project_id,revision_no,parent_revision_id,status,detection_mode,
                    source_asset_id,source_sha256,source_generation,transcript_revision_id,transcript_fingerprint,transcript_generation,
                    sync_plan_id,sync_plan_sha256,plan_json,plan_sha256,created_at) VALUES(?,?,?,?,'DRAFT',?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (revision_id, project_id, number, pointer["revision_id"] if pointer else None, detection_mode,
                     deps["source_asset_id"], deps["source_sha256"], deps["source_generation"], deps["transcript_revision_id"],
                     deps["transcript_fingerprint"], deps["transcript_generation"], sync_plan_id, deps["sync_plan_sha256"], plan_json, plan_sha, stamp))
                next_version = version + 1
                if pointer:
                    changed = connection.execute("UPDATE project_subtitle_review_drafts SET revision_id=?,lock_version=?,updated_at=? WHERE project_id=? AND lock_version=?",
                        (revision_id, next_version, stamp, project_id, version)).rowcount
                    if changed != 1: raise RenderError("subtitle_review_revision_conflict")
                else:
                    connection.execute("INSERT INTO project_subtitle_review_drafts(project_id,revision_id,lock_version,updated_at) VALUES(?,?,?,?)", (project_id, revision_id, next_version, stamp))
                response = {"revision_id": revision_id, "revision_no": number, "status": "DRAFT", "lock_version": next_version,
                    "plan_sha256": plan_sha, "plan": payload}
                connection.execute("INSERT INTO idempotency_records(scope,idempotency_key,request_digest,project_id,response_json,created_at) VALUES(?,?,?,?,?,?)",
                    (scope, idempotency_key, request_digest, project_id, json.dumps(response, ensure_ascii=False), stamp))
                connection.commit(); return response
            except BaseException:
                connection.rollback(); raise

    def approve(self, project_id: str, *, expected_revision_id: str, expected_lock_version: int, expected_active_generation: int,
                idempotency_key: str) -> dict[str, Any]:
        self.jobs.validate_idempotency_key(idempotency_key)
        with closing(self.database.connect()) as connection:
            pointer = connection.execute("""SELECT d.revision_id,d.lock_version,r.* FROM project_subtitle_review_drafts d
                JOIN subtitle_review_revisions r ON r.project_id=d.project_id AND r.id=d.revision_id
                WHERE d.project_id=?""", (project_id,)).fetchone()
            active = connection.execute("SELECT revision_id,generation FROM project_active_subtitle_reviews WHERE project_id=?", (project_id,)).fetchone()
        if (not pointer or pointer["id"] != expected_revision_id or pointer["lock_version"] != expected_lock_version
                or pointer["status"] != "DRAFT"):
            raise RenderError("subtitle_review_revision_conflict")
        if (active["generation"] if active else 0) != expected_active_generation:
            raise RenderError("subtitle_review_approval_conflict")
        plan, deps = self._context(project_id, pointer["sync_plan_id"])
        if self._deps(pointer) != {key: deps[key] for key in self._deps(pointer)}:
            raise RenderError("subtitle_review_dependencies_stale")
        source_plan = _plan_from_json(pointer["plan_json"])
        if source_plan.review_status != "REVIEW_REQUIRED":
            raise RenderError("subtitle_review_not_approvable")
        if source_plan.detection_mode == "FIXED_REGION":
            if not source_plan.manual_mask_intervals:
                raise RenderError("subtitle_review_not_approvable")
            reviewed = replace(source_plan, review_status="VERIFIED", manual_mask_intervals=tuple(
                replace(mask, review_status="VERIFIED") for mask in source_plan.manual_mask_intervals))
        elif source_plan.detection_mode == "DYNAMIC_REGION":
            decisions = {key.removeprefix("review_decision:"): value for key, value in source_plan.calibration_metadata
                if key.startswith("review_decision:")}
            accepted_events = [event for event in source_plan.events if decisions.get(event.event_id) == "ACCEPT"]
            if (not decisions or not accepted_events
                    or any(value not in {"ACCEPT", "REJECT"} for value in decisions.values())
                    or {event.event_id for event in source_plan.events} != set(decisions)
                    or any(not event.translation_unit_ids for event in accepted_events)):
                raise RenderError("subtitle_review_not_approvable")
            reviewed = replace(source_plan, review_status="VERIFIED", events=tuple(
                replace(event, review_status="VERIFIED", temporal_status="FRAME_VERIFIED") for event in accepted_events))
        else:
            raise RenderError("subtitle_review_not_approvable")
        payload = json.loads(reviewed.to_json())
        plan_json = _canonical(payload)
        plan_sha = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
        request_digest = self.jobs._digest({"project_id": project_id, "draft_revision_id": pointer["revision_id"],
            "expected_revision_id": expected_revision_id, "expected_lock_version": expected_lock_version,
            "expected_active_generation": expected_active_generation})
        scope = f"subtitle_review:approve:{project_id}"
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                previous = connection.execute("SELECT request_digest,response_json FROM idempotency_records WHERE scope=? AND idempotency_key=?", (scope, idempotency_key)).fetchone()
                if previous:
                    if previous["request_digest"] != request_digest:
                        raise IdempotencyConflict
                    connection.commit()
                    return json.loads(previous["response_json"])
                current = connection.execute("SELECT revision_id,lock_version FROM project_subtitle_review_drafts WHERE project_id=?", (project_id,)).fetchone()
                active_now = connection.execute("SELECT revision_id,generation FROM project_active_subtitle_reviews WHERE project_id=?", (project_id,)).fetchone()
                if (not current or current["revision_id"] != pointer["revision_id"] or current["lock_version"] != expected_lock_version
                        or (active_now["generation"] if active_now else 0) != expected_active_generation):
                    raise RenderError("subtitle_review_approval_conflict")
                self._check_expected_deps(connection, project_id, deps)
                next_no = connection.execute("SELECT COALESCE(MAX(revision_no),0)+1 FROM subtitle_review_revisions WHERE project_id=?", (project_id,)).fetchone()[0]
                reviewed_id, stamp = str(uuid.uuid4()), utc_now()
                connection.execute("""INSERT INTO subtitle_review_revisions(id,project_id,revision_no,parent_revision_id,status,detection_mode,
                    source_asset_id,source_sha256,source_generation,transcript_revision_id,transcript_fingerprint,transcript_generation,
                    sync_plan_id,sync_plan_sha256,plan_json,plan_sha256,created_at) VALUES(?,?,?,?, 'REVIEWED','FIXED_REGION',?,?,?,?,?,?,?,?,?,?,?)""",
                    (reviewed_id, project_id, next_no, pointer["revision_id"], deps["source_asset_id"], deps["source_sha256"],
                     deps["source_generation"], deps["transcript_revision_id"], deps["transcript_fingerprint"], deps["transcript_generation"],
                     deps["sync_plan_id"], deps["sync_plan_sha256"], plan_json, plan_sha, stamp))
                new_generation = expected_active_generation + 1
                if active_now:
                    changed = connection.execute("UPDATE project_active_subtitle_reviews SET revision_id=?,generation=?,updated_at=? WHERE project_id=? AND generation=?",
                        (reviewed_id, new_generation, stamp, project_id, expected_active_generation)).rowcount
                    if changed != 1:
                        raise RenderError("subtitle_review_approval_conflict")
                else:
                    connection.execute("INSERT INTO project_active_subtitle_reviews(project_id,revision_id,generation,updated_at) VALUES(?,?,?,?)",
                        (project_id, reviewed_id, new_generation, stamp))
                response = {"revision_id": reviewed_id, "revision_no": next_no, "status": "REVIEWED",
                            "generation": new_generation, "plan_sha256": plan_sha, "plan": payload}
                connection.execute("INSERT INTO idempotency_records(scope,idempotency_key,request_digest,project_id,response_json,created_at) VALUES(?,?,?,?,?,?)",
                    (scope, idempotency_key, request_digest, project_id, json.dumps(response, ensure_ascii=False), stamp))
                connection.commit()
                return response
            except BaseException:
                connection.rollback()
                raise

    def active_plan(self, project_id: str, sync_plan_id: str) -> tuple[SubtitleRegionPlan, dict[str, Any]]:
        with closing(self.database.connect()) as connection:
            row = connection.execute("""SELECT r.*,a.generation FROM project_active_subtitle_reviews a
                JOIN subtitle_review_revisions r ON r.project_id=a.project_id AND r.id=a.revision_id
                WHERE a.project_id=?""", (project_id,)).fetchone()
        if not row:
            raise RenderError("subtitle_review_missing")
        if row["status"] != "REVIEWED" or row["sync_plan_id"] != sync_plan_id:
            raise RenderError("subtitle_review_stale")
        _plan, deps = self._context(project_id, sync_plan_id)
        if self._deps(row) != {key: deps[key] for key in self._deps(row)}:
            raise RenderError("subtitle_review_stale")
        plan = _plan_from_json(row["plan_json"])
        if (hashlib.sha256(row["plan_json"].encode("utf-8")).hexdigest() != row["plan_sha256"]
                or plan.fingerprint != json.loads(row["plan_json"]).get("plan_sha256")):
            raise RenderError("subtitle_review_digest_invalid")
        return plan, {"revision_id": row["id"], "plan_sha256": row["plan_sha256"], "generation": row["generation"]}

    def state(self, project_id: str, sync_plan_id: str | None) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            draft = connection.execute("""SELECT r.id,r.revision_no,r.status,r.plan_json,r.plan_sha256,d.lock_version
                FROM project_subtitle_review_drafts d JOIN subtitle_review_revisions r ON r.project_id=d.project_id AND r.id=d.revision_id
                WHERE d.project_id=?""", (project_id,)).fetchone()
            active = connection.execute("""SELECT r.id,r.revision_no,r.status,r.plan_json,r.plan_sha256,a.generation
                FROM project_active_subtitle_reviews a JOIN subtitle_review_revisions r ON r.project_id=a.project_id AND r.id=a.revision_id
                WHERE a.project_id=?""", (project_id,)).fetchone()
        active_value = dict(active) if active else None
        if active_value and sync_plan_id:
            try:
                self.active_plan(project_id, sync_plan_id)
                active_value["is_current"] = True
            except RenderError:
                active_value["is_current"] = False
        return {"draft": ({**dict(draft), "plan": json.loads(draft["plan_json"])} if draft else None),
                "active": ({**active_value, "plan": json.loads(active_value["plan_json"])} if active_value else None)}

    def create_preparation_job(self, project_id: str, *, sync_plan_id: str,
                               detection_mode: str, idempotency_key: str) -> dict[str, Any]:
        if detection_mode not in {"FIXED_REGION", "DYNAMIC_REGION"}:
            raise RenderError("subtitle_detection_mode_invalid")
        self.jobs.validate_idempotency_key(idempotency_key)
        _plan, deps = self._context(project_id, sync_plan_id)
        sampling = ("fixed=0-10s@2fps;accepted-speech-fallback<=60s;review-gated-v2" if detection_mode == "FIXED_REGION"
                    else "dynamic=0.5fps+multi-band-change;refinement-budget=60;review-gated-v2")
        fingerprint = observation_cache_fingerprint(source_sha256=deps["source_sha256"],
            display_width=deps["display_width"], display_height=deps["display_height"],
            detector_model_id="PP-OCRv5_mobile_det", recognizer_model_id="PP-OCRv5_mobile_rec",
            runtime_version="paddleocr=3.8.0;paddlepaddle=3.2.0;paddlex=3.8.0;python=3.11.9",
            sampling_config=f"{detection_mode}:{sampling}")
        snapshot = {"schema_version": 1, "kind": "subtitle_preparation", "sync_plan_id": sync_plan_id,
            "source_sha256": deps["source_sha256"], "source_generation": deps["source_generation"],
            "transcript_revision_id": deps["transcript_revision_id"],
            "transcript_fingerprint": deps["transcript_fingerprint"],
            "transcript_generation": deps["transcript_generation"], "detection_mode": detection_mode,
            "cache_fingerprint": fingerprint, "sampling_config": sampling,
            "display_width": deps["display_width"], "display_height": deps["display_height"]}
        return self.jobs.create_job(project_id, "subtitle_prepare", snapshot, idempotency_key,
            request_digest_value={"project_id": project_id, "snapshot": snapshot})

    def preparation_result(self, project_id: str, job_id: str, artifacts: ArtifactPublicationService) -> dict[str, Any]:
        job = self.jobs.get_job(job_id, project_id)
        if job["kind"] != "subtitle_prepare":
            raise RenderError("subtitle_preparation_job_not_found")
        with closing(self.database.connect()) as connection:
            artifact = connection.execute("SELECT id FROM artifacts WHERE producer_job_id=? AND project_id=? AND kind='subtitle_observations' AND status='READY'", (job_id, project_id)).fetchone()
        value = None
        if artifact:
            verified = artifacts.verify_ready(artifact["id"], project_id)
            value = json.loads(artifacts._path(verified["managed_relative_path"]).read_text(encoding="utf-8"))
        return {"job": job, "artifact_id": artifact["id"] if artifact else None, "result": value}


class SubtitleObservationValidator:
    version = "subtitle-observations-v1"

    def validate(self, path: Path) -> dict[str, Any]:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if (value.get("schema_version") != 1 or len(value.get("source_sha256", "")) != 64
                    or value.get("detection_mode") not in {"FIXED_REGION", "DYNAMIC_REGION"}
                    or not isinstance(value.get("observations"), list)
                    or not isinstance(value.get("sampled_frame_count"), int)):
                raise ValueError
            for raw in value["observations"]:
                OcrObservation(pts_us=raw["pts_us"], frame_duration_us=raw["frame_duration_us"],
                    display_width=raw["display_width"], display_height=raw["display_height"],
                    polygon=tuple(tuple(point) for point in raw["polygon"]), text=raw["text"],
                    detection_confidence=raw["detection_confidence"],
                    recognition_confidence=raw["recognition_confidence"], frame_verified=False)
            return {"source_sha256": value["source_sha256"], "detection_mode": value["detection_mode"],
                    "observation_count": len(value["observations"]), "sampled_frame_count": value["sampled_frame_count"]}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            from app.artifacts import ArtifactError
            raise ArtifactError("subtitle_observations_invalid") from exc


class SubtitlePreparationWorker:
    KIND = "subtitle_prepare"

    def __init__(self, service: SubtitleReviewService, artifacts: ArtifactPublicationService):
        self.service, self.jobs, self.artifacts, self.database = service, service.jobs, artifacts, service.database
        self.artifacts.validators.setdefault("subtitle_observations", SubtitleObservationValidator())
        self.python = Path(os.environ.get("AUTODUB_PADDLEOCR_PYTHON", r"D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe"))
        self.models = Path(os.environ.get("AUTODUB_PADDLEOCR_MODELS", r"D:\AI\PaddleOCR-manual\models"))
        self.tool = Path(__file__).resolve().parents[2] / "tools" / "paddleocr_render_worker.py"
        self.stop_event = threading.Event()
        self.active_job_id: str | None = None
        self.last_worker_diagnostic = ""
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread and self.thread.is_alive(): return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="autodub-subtitle-worker", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        thread = self.thread
        if thread and thread.is_alive(): thread.join(timeout=10)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                if not self.run_once(): self.stop_event.wait(0.25)
            except JobConflict:
                self.stop_event.wait(0.25)
            except BaseException:
                self.stop_event.wait(0.5)

    def _cancelled(self, job_id: str) -> bool:
        if self.stop_event.is_set(): return True
        with closing(self.database.connect()) as connection:
            row = connection.execute("SELECT cancel_requested,status FROM jobs WHERE id=?", (job_id,)).fetchone()
        return not row or bool(row["cancel_requested"]) or row["status"] == "CANCEL_REQUESTED"

    def run_once(self) -> bool:
        if self.stop_event.is_set(): return False
        job = self.jobs.claim_next_job(self.KIND)
        if not job: return False
        with self.lock: self.active_job_id = job["id"]
        try: self._process(job)
        finally:
            with self.lock: self.active_job_id = None
        return True

    def _source_segments(self, project_id: str, transcript_revision_id: str, tts_manifest_id: str):
        with closing(self.database.connect()) as connection:
            rows = connection.execute("""SELECT rs.row_id,rs.start_us,rs.end_us,rs.text,
                (SELECT GROUP_CONCAT(cgs.source_id) FROM coverage_group_members gm
                 JOIN coverage_group_sources cgs ON cgs.project_id=gm.project_id AND cgs.revision_id=gm.revision_id AND cgs.group_id=gm.group_id
                 WHERE gm.project_id=rs.project_id AND gm.revision_id=rs.revision_id AND gm.row_id=rs.row_id) AS source_ids
                FROM revision_segments rs WHERE rs.project_id=? AND rs.revision_id=? ORDER BY rs.position""",
                (project_id, transcript_revision_id)).fetchall()
            tts = connection.execute("SELECT id FROM tts_runs WHERE project_id=? AND manifest_artifact_id=?", (project_id, tts_manifest_id)).fetchone()
            units = connection.execute("SELECT unit_id,source_segment_ids_json FROM tts_run_units WHERE project_id=? AND tts_run_id=? AND status='READY' ORDER BY position",
                (project_id, tts["id"] if tts else "")).fetchall()
        source_to_units: dict[str, list[str]] = {}
        for unit in units:
            for source_id in json.loads(unit["source_segment_ids_json"]):
                source_to_units.setdefault(source_id, []).append(unit["unit_id"])
        result = []
        for row in rows:
            source_ids = [item for item in (row["source_ids"] or "").split(",") if item]
            unit_ids = tuple(dict.fromkeys(unit for source_id in source_ids for unit in source_to_units.get(source_id, [])))
            result.append(SourceTranscriptSegment(row["row_id"], row["start_us"], row["end_us"], row["text"], unit_ids))
        return result

    def _process(self, job: dict[str, Any]) -> None:
        job_id, attempt_id = job["id"], job["attempt"]["id"]
        process: subprocess.Popen | None = None
        work: Path | None = None
        try:
            with closing(self.database.connect()) as connection:
                snapshot = json.loads(connection.execute("SELECT input_snapshot FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
            if not self.python.is_file() or not self.models.is_dir() or not self.tool.is_file():
                raise RenderError("subtitle_ocr_runtime_missing")
            plan = self.service.validator.prepare(job["project_id"], snapshot["sync_plan_id"])
            if plan.source_sha256 != snapshot["source_sha256"] or plan.source_generation != snapshot["source_generation"]:
                raise RenderError("subtitle_preparation_stale")
            self.service._context(job["project_id"], snapshot["sync_plan_id"])
            cache_fp = snapshot["cache_fingerprint"]
            with closing(self.database.connect()) as connection:
                cached = connection.execute("SELECT observations_json FROM subtitle_observation_cache WHERE fingerprint=? AND project_id=?",
                    (cache_fp, job["project_id"])).fetchone()
            if cached:
                payload = json.loads(cached["observations_json"])
                payload["cache_hit"] = True
            else:
                self.jobs.update_attempt_progress(job_id, attempt_id, {"phase": "sample_and_ocr"})
                scratch_root = self.artifacts._ensure_directory(PurePosixPath("scratch/subtitles"))
                with tempfile.TemporaryDirectory(dir=scratch_root, prefix=f"{job_id}-") as tmp:
                    work = Path(tmp)
                    transcript_segments = self._source_segments(job["project_id"], plan.source_transcript_revision_id or "", plan.tts_manifest_artifact_id)
                    source_info = probe_media(plan.source_path)
                    manifest = {"source_path": str(plan.source_path), "source_sha256": plan.source_sha256,
                        "detection_mode": snapshot["detection_mode"], "rotation": source_info["rotation"],
                        "transcript_segments": [{"start_us": item.start_us, "end_us": item.end_us, "text": item.text} for item in transcript_segments]}
                    manifest_path = work / "input.json"
                    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
                    output_dir = work / "result"
                    log_path = work / "worker.log"
                    with log_path.open("wb") as log:
                        process = subprocess.Popen([str(self.python), str(self.tool), "--input", str(manifest_path),
                            "--output", str(output_dir), "--models", str(self.models)], cwd=str(self.tool.parents[1]),
                            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                        deadline = time.monotonic() + 900
                        while process.poll() is None:
                            if self._cancelled(job_id):
                                process.terminate()
                                try: process.wait(timeout=3)
                                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
                                raise RenderError("job_cancelled")
                            if time.monotonic() >= deadline:
                                process.terminate()
                                try: process.wait(timeout=3)
                                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
                                raise RenderError("subtitle_ocr_timeout")
                            time.sleep(0.2)
                    process = None
                    result_path = output_dir / "observations.json"
                    if not result_path.is_file():
                        diagnostic = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.is_file() else ""
                        self.last_worker_diagnostic = "\n".join(diagnostic.splitlines()[-12:])
                        if "subtitle_ocr_models_missing" in diagnostic:
                            raise RenderError("subtitle_ocr_models_missing")
                        raise RenderError("subtitle_ocr_failed")
                    payload = json.loads(result_path.read_text(encoding="utf-8"))
                    payload["cache_hit"] = False
            current = self.service.validator.prepare(job["project_id"], snapshot["sync_plan_id"])
            if current.source_sha256 != snapshot["source_sha256"] or self._cancelled(job_id):
                raise RenderError("subtitle_preparation_stale" if not self._cancelled(job_id) else "job_cancelled")
            if snapshot["detection_mode"] == "FIXED_REGION":
                observations = tuple(OcrObservation(**{**item, "polygon": tuple(tuple(point) for point in item["polygon"])})
                    for item in payload.get("observations", []))
                _current_plan, deps = self.service._context(job["project_id"], snapshot["sync_plan_id"])
                calibrated = calibrate_fixed_region(observations=observations, source_sha256=deps["source_sha256"],
                    display_width=deps["display_width"], display_height=deps["display_height"],
                    detector_model_id=payload["detector_model_id"], recognizer_model_id=payload["recognizer_model_id"],
                    runtime_version=payload["runtime_version"], sampling_config=payload["sampling_config"],
                    transcript_dependency_fingerprint=deps["transcript_fingerprint"])
                payload["fixed_calibration"] = json.loads(calibrated.to_json())
            encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            content_fp = hashlib.sha256(encoded).hexdigest()
            with tempfile.TemporaryFile(dir=self.artifacts._ensure_directory(PurePosixPath("scratch/subtitles"))) as stream:
                stream.write(encoded); stream.seek(0)
                artifact = self.artifacts.publish(project_id=job["project_id"], job_id=job_id, attempt_id=attempt_id,
                    kind="subtitle_observations", input_fingerprint=job["input_fingerprint"], content_fingerprint=content_fp,
                    fingerprint_version=1, source=stream,
                    ready_hook=lambda connection, artifact_id: self._persist_cache(connection, snapshot, job["project_id"], payload))
            evidence = self.artifacts.completion_evidence(job_id, attempt_id, [artifact["id"]])
            self.jobs.complete_attempt(job_id, attempt_id, evidence)
        except (RenderError, ArtifactError, JobConflict, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            if process is not None and process.poll() is None:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
            self.jobs.fail_attempt(job_id, attempt_id, getattr(exc, "code", "subtitle_preparation_failed"),
                retryable=getattr(exc, "code", "") in {"subtitle_ocr_timeout", "subtitle_ocr_failed"})

    @staticmethod
    def _persist_cache(connection: sqlite3.Connection, snapshot: dict[str, Any], project_id: str, payload: dict[str, Any]):
        connection.execute("""INSERT OR REPLACE INTO subtitle_observation_cache(fingerprint,project_id,source_sha256,
            detector_model_id,recognizer_model_id,runtime_version,sampling_config,observations_json,created_at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (snapshot["cache_fingerprint"], project_id, snapshot["source_sha256"],
            payload["detector_model_id"], payload["recognizer_model_id"], payload["runtime_version"],
            payload["sampling_config"], json.dumps(payload, ensure_ascii=False, sort_keys=True), utc_now()))
