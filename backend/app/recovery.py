"""Idempotent local startup recovery for Jobs and artifact publication manifests."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from app.artifacts import ArtifactPublicationService
from app.database import Database, utc_now
from app.jobs import JobService


_FINDING_CODE = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


class StartupRecovery:
    def __init__(self, database: Database, jobs: JobService, artifacts: ArtifactPublicationService):
        self.database = database
        self.jobs = jobs
        self.artifacts = artifacts

    def _record_finding(self, relative_path: str, finding_code: str) -> None:
        normalized = Path(relative_path).as_posix()
        if (not normalized or normalized.startswith("/") or "\\" in normalized or
            any(part in {"", ".", ".."} for part in normalized.split("/")) or
            not _FINDING_CODE.fullmatch(finding_code)):
            raise ValueError("Unsafe recovery finding.")
        with closing(self.database.connect()) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO recovery_findings(id,relative_path,finding_code,created_at,status) VALUES(?,?,?,?,'OPEN')",
                (str(uuid.uuid4()), normalized, finding_code, utc_now()),
            )

    def _reconcile_jobs(self) -> dict[str, int]:
        stamp = utc_now()
        interrupted_jobs = 0
        interrupted_attempts = 0
        inconsistent_terminal = []
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute("UPDATE job_attempts SET status='FAILED',ended_at=?,error_code='translation_provider_retired',retryable=0 WHERE status='RUNNING' AND job_id IN (SELECT id FROM jobs WHERE kind IN ('gemini_translation','cloudflare_translation') AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED'))", (stamp,))
                connection.execute("UPDATE job_attempts SET error_code='translation_provider_retired',retryable=0 WHERE job_id IN (SELECT id FROM jobs WHERE kind IN ('gemini_translation','cloudflare_translation') AND status IN ('FAILED','INTERRUPTED')) AND status IN ('FAILED','INTERRUPTED')")
                connection.execute("UPDATE translation_runs SET status='FAILED',error_code='translation_provider_retired',completed_at=? WHERE producer_job_id IN (SELECT id FROM jobs WHERE kind IN ('gemini_translation','cloudflare_translation') AND status IN ('QUEUED','RUNNING','CANCEL_REQUESTED')) AND status NOT IN ('READY','STALE')", (stamp,))
                connection.execute("UPDATE jobs SET status='CANCELLED',cancel_requested=1,lock_version=lock_version+1,updated_at=? WHERE kind IN ('gemini_translation','cloudflare_translation') AND status IN ('QUEUED','CANCEL_REQUESTED')", (stamp,))
                connection.execute("UPDATE jobs SET status='FAILED',cancel_requested=0,lock_version=lock_version+1,updated_at=? WHERE kind IN ('gemini_translation','cloudflare_translation') AND status='RUNNING'", (stamp,))
                connection.execute("UPDATE translation_runs SET error_code='translation_provider_retired' WHERE status NOT IN ('READY','STALE') AND producer_job_id IN (SELECT id FROM jobs WHERE kind IN ('gemini_translation','cloudflare_translation') AND status IN ('FAILED','INTERRUPTED','CANCELLED'))")
                retired = "SELECT id FROM jobs WHERE kind IN ('edge_tts_batch','edge_tts_preview')"
                connection.execute(f"""UPDATE tts_provider_calls SET status='INTERRUPTED',completed_at=?,error_code='tts_provider_retired'
                    WHERE status='RUNNING' AND job_attempt_id IN (SELECT id FROM job_attempts WHERE job_id IN ({retired}))""", (stamp,))
                connection.execute(f"""UPDATE job_attempts SET status='CANCELLED',ended_at=?,error_code='tts_provider_retired',retryable=0
                    WHERE status='RUNNING' AND job_id IN ({retired})""", (stamp,))
                connection.execute(f"""UPDATE job_attempts SET retryable=0
                    WHERE retryable=1 AND job_id IN ({retired})""")
                connection.execute(f"""UPDATE tts_run_units SET status='CANCELLED',retryable=0,error_code='tts_provider_retired',updated_at=?
                    WHERE status IN ('QUEUED','RUNNING') AND tts_run_id IN (SELECT id FROM tts_runs WHERE producer_job_id IN ({retired}))""", (stamp,))
                connection.execute(f"""UPDATE tts_run_units SET retryable=0 WHERE retryable=1
                    AND tts_run_id IN (SELECT id FROM tts_runs WHERE producer_job_id IN ({retired}))""")
                connection.execute(f"""UPDATE tts_runs SET status='CANCELLED',completed_at=?
                    WHERE status IN ('QUEUED','RUNNING') AND producer_job_id IN ({retired})""", (stamp,))
                connection.execute(f"""UPDATE jobs SET status='CANCEL_REQUESTED',cancel_requested=1,lock_version=lock_version+1,updated_at=?
                    WHERE status='RUNNING' AND id IN ({retired})""", (stamp,))
                connection.execute(f"""UPDATE jobs SET status='CANCELLED',cancel_requested=1,lock_version=lock_version+1,updated_at=?
                    WHERE status IN ('QUEUED','CANCEL_REQUESTED') AND id IN ({retired})""", (stamp,))
                connection.execute("""UPDATE translation_runs SET status='CANCELLED',error_code='job_cancelled'
                    WHERE provider='local' AND status='READY' AND producer_job_id IN
                        (SELECT id FROM jobs WHERE status='CANCELLED')""")
                connection.execute("""UPDATE translation_runs SET status='STALE',error_code='translation_input_stale'
                    WHERE provider='local' AND status='READY' AND producer_job_id IN
                        (SELECT job_id FROM job_attempts WHERE activation_outcome='STALE' AND status='SUCCEEDED')""")
                cancelled_tts = """SELECT id FROM jobs
                    WHERE kind IN ('vieneu_batch','vieneu_preview') AND status='CANCEL_REQUESTED'"""
                connection.execute(f"""UPDATE tts_run_units SET status='CANCELLED',retryable=0,error_code='job_cancelled',updated_at=?
                    WHERE status IN ('QUEUED','RUNNING') AND tts_run_id IN
                        (SELECT id FROM tts_runs WHERE producer_job_id IN ({cancelled_tts}))""", (stamp,))
                connection.execute(f"""UPDATE tts_runs SET status='CANCELLED',completed_at=?
                    WHERE producer_job_id IN ({cancelled_tts}) AND status IN ('QUEUED','RUNNING','PARTIAL')""", (stamp,))
                connection.execute(f"""UPDATE job_attempts SET status='CANCELLED',ended_at=?,error_code='job_cancelled',retryable=0
                    WHERE status='RUNNING' AND job_id IN ({cancelled_tts})""", (stamp,))
                connection.execute(f"""UPDATE jobs SET status='CANCELLED',lock_version=lock_version+1,updated_at=?
                    WHERE id IN ({cancelled_tts})""", (stamp,))
                # A runtime request cannot survive a backend process. Keep its history and cursor,
                # then let the existing Job retry path continue from committed READY Units.
                connection.execute("UPDATE local_translation_requests SET status='INTERRUPTED',error_code='process_interrupted',completed_at=? WHERE status='RUNNING'", (stamp,))
                connection.execute("UPDATE tts_provider_calls SET status='INTERRUPTED',completed_at=?,error_code='process_interrupted' WHERE status='RUNNING' AND job_attempt_id IN (SELECT id FROM job_attempts WHERE status='RUNNING')", (stamp,))
                local_state_errors = {}
                local_states = connection.execute("""SELECT s.run_id,r.producer_job_id,s.next_position,
                    SUM(CASE WHEN u.status='READY' THEN 1 ELSE 0 END) AS ready_count,
                    SUM(CASE WHEN u.position>=s.next_position AND u.status='READY' THEN 1 ELSE 0 END) AS ready_after_cursor,
                    SUM(CASE WHEN u.position<s.next_position AND u.status<>'READY' THEN 1 ELSE 0 END) AS missing_before_cursor
                    FROM local_translation_state s JOIN translation_runs r ON r.id=s.run_id
                    JOIN translation_units u ON u.run_id=s.run_id GROUP BY s.run_id""").fetchall()
                for state in local_states:
                    if state["ready_count"] != state["next_position"] or state["ready_after_cursor"] or state["missing_before_cursor"]:
                        local_state_errors[state["producer_job_id"]] = state["run_id"]
                rows = connection.execute(
                    """SELECT j.id,j.status,
                              EXISTS(SELECT 1 FROM job_attempts a WHERE a.job_id=j.id AND a.status='RUNNING') AS has_running
                       FROM jobs j
                       WHERE j.status IN ('RUNNING','CANCEL_REQUESTED')
                          OR (j.status='QUEUED' AND EXISTS(SELECT 1 FROM job_attempts a WHERE a.job_id=j.id AND a.status='RUNNING'))
                       ORDER BY j.created_at,j.id"""
                ).fetchall()
                for job in rows:
                    local_error = job["id"] in local_state_errors
                    interrupted_attempts += connection.execute(
                        """UPDATE job_attempts SET status='INTERRUPTED',ended_at=?,error_code=?,retryable=?
                           WHERE job_id=? AND status='RUNNING'""",
                        (stamp, "local_recovery_state_invalid" if local_error else "process_interrupted", 0 if local_error else 1, job["id"]),
                    ).rowcount
                    changed = connection.execute(
                        """UPDATE jobs SET status='INTERRUPTED',cancel_requested=0,lock_version=lock_version+1,updated_at=?
                           WHERE id=? AND status=?""",
                        (stamp, job["id"], job["status"]),
                    ).rowcount
                    interrupted_jobs += changed
                    tts_run = connection.execute("SELECT id FROM tts_runs WHERE producer_job_id=?", (job["id"],)).fetchone()
                    if tts_run:
                        connection.execute("UPDATE tts_run_units SET status='QUEUED',retryable=1,error_code='process_interrupted',updated_at=? WHERE tts_run_id=? AND status='RUNNING'", (stamp,tts_run["id"]))
                        connection.execute("UPDATE tts_runs SET status=CASE WHEN EXISTS(SELECT 1 FROM tts_run_units WHERE tts_run_id=? AND status='READY') THEN 'PARTIAL' ELSE 'FAILED' END,completed_at=? WHERE id=? AND status NOT IN ('READY','STALE','CANCELLED')", (tts_run["id"],stamp,tts_run["id"]))
                    if local_error:
                        connection.execute("UPDATE translation_runs SET status='FAILED',error_code='local_recovery_state_invalid',completed_at=? WHERE id=? AND status NOT IN ('READY','STALE')",(stamp,local_state_errors[job["id"]]))
                    elif connection.execute("SELECT 1 FROM jobs WHERE id=? AND kind='local_translation'",(job["id"],)).fetchone():
                        connection.execute("UPDATE translation_runs SET status='FAILED',error_code='process_interrupted',completed_at=? WHERE producer_job_id=? AND status NOT IN ('READY','STALE')",(stamp,job["id"]))
                inconsistent_terminal = connection.execute(
                    """SELECT j.id FROM jobs j WHERE j.status IN ('CANCELLED','READY','FAILED','INTERRUPTED')
                         AND EXISTS(SELECT 1 FROM job_attempts a WHERE a.job_id=j.id AND a.status='RUNNING')"""
                ).fetchall()
                for job in inconsistent_terminal:
                    interrupted_attempts += connection.execute(
                        """UPDATE job_attempts SET status='INTERRUPTED',ended_at=?,error_code='process_interrupted',retryable=1
                           WHERE job_id=? AND status='RUNNING'""",
                        (stamp, job["id"]),
                    ).rowcount
                    interrupted_jobs += connection.execute(
                        """UPDATE jobs SET status='INTERRUPTED',cancel_requested=0,lock_version=lock_version+1,updated_at=?
                           WHERE id=? AND status IN ('CANCELLED','READY','FAILED')""",
                        (stamp, job["id"]),
                    ).rowcount
                    tts_run = connection.execute("SELECT id FROM tts_runs WHERE producer_job_id=?", (job["id"],)).fetchone()
                    if tts_run:
                        connection.execute("UPDATE tts_run_units SET status='QUEUED',retryable=1,error_code='process_interrupted',updated_at=? WHERE tts_run_id=? AND status='RUNNING'", (stamp,tts_run["id"]))
                        connection.execute("UPDATE tts_runs SET status=CASE WHEN EXISTS(SELECT 1 FROM tts_run_units WHERE tts_run_id=? AND status='READY') THEN 'PARTIAL' ELSE 'FAILED' END,completed_at=? WHERE id=? AND status NOT IN ('READY','STALE','CANCELLED')", (tts_run["id"],stamp,tts_run["id"]))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        for row in inconsistent_terminal:
            self._record_finding(f"jobs/{row['id']}", "terminal_job_has_running_attempt")
        return {"jobs_interrupted": interrupted_jobs, "attempts_interrupted": interrupted_attempts,
                "terminal_inconsistencies_reconciled": len(inconsistent_terminal)}

    def _manifest_paths(self) -> set[str]:
        with closing(self.database.connect()) as connection:
            rows = connection.execute("SELECT staging_relative_path,managed_relative_path FROM artifacts").fetchall()
        return {path for row in rows for path in (row["staging_relative_path"], row["managed_relative_path"])}

    def _scan_artifact_tree(self, root: Path, known_paths: set[str]) -> int:
        findings = 0
        if not root.exists():
            return findings

        def visit(directory: Path) -> None:
            nonlocal findings
            try:
                info = directory.lstat()
                if directory.is_symlink() or not directory.is_dir():
                    self._record_finding(directory.relative_to(self.database.data_root).as_posix(), "unsafe_artifact_directory")
                    findings += 1
                    return
                if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                    self._record_finding(directory.relative_to(self.database.data_root).as_posix(), "unsafe_artifact_directory")
                    findings += 1
                    return
                entries = list(os.scandir(directory))
            except OSError:
                self._record_finding(directory.relative_to(self.database.data_root).as_posix(), "artifact_inventory_unavailable")
                findings += 1
                return
            for entry in entries:
                path = Path(entry.path)
                relative = path.relative_to(self.database.data_root).as_posix()
                try:
                    entry_info = path.lstat()
                except OSError:
                    self._record_finding(relative, "artifact_inventory_unavailable")
                    findings += 1
                    continue
                reparse = getattr(entry_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
                if reparse or path.is_symlink():
                    self._record_finding(relative, "unsafe_artifact_path")
                    findings += 1
                elif path.is_dir():
                    visit(path)
                elif path.is_file() and relative not in known_paths:
                    self._record_finding(relative, "orphan_file")
                    findings += 1
                elif not path.is_file():
                    self._record_finding(relative, "unsafe_artifact_path")
                    findings += 1

        visit(root)
        return findings

    def _inventory_orphans(self, known_paths: set[str]) -> int:
        findings = 0
        staging = self.database.data_root / "staging" / "artifacts"
        findings += self._scan_artifact_tree(staging, known_paths)
        projects_root = self.database.data_root / "projects"
        if projects_root.exists():
            try:
                root_info = projects_root.lstat()
                if projects_root.is_symlink() or getattr(root_info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                    self._record_finding("projects", "unsafe_artifact_directory")
                    return findings + 1
                project_dirs = list(os.scandir(projects_root))
            except OSError:
                self._record_finding("projects", "artifact_inventory_unavailable")
                return findings + 1
            for project_entry in project_dirs:
                project_path = Path(project_entry.path)
                if project_path.is_symlink():
                    self._record_finding(project_path.relative_to(self.database.data_root).as_posix(), "unsafe_artifact_directory")
                    findings += 1
                    continue
                if not project_path.is_dir():
                    continue
                artifacts_dir = project_path / "artifacts"
                findings += self._scan_artifact_tree(artifacts_dir, known_paths)
        return findings

    def _reconcile_render_exports(self) -> dict[str, int]:
        """Close interrupted export copies from their verified artifact, without re-encoding."""
        with closing(self.database.connect()) as connection:
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='render_export_records'").fetchone() is None:
                return {"render_exports_recovered": 0, "render_exports_interrupted": 0}
            rows = connection.execute("""SELECT e.id,e.destination_path,e.directory_identity_json,e.artifact_id,
                e.project_id FROM render_export_records e WHERE e.status='PENDING' ORDER BY e.created_at,e.id""").fetchall()
        recovered = failed = 0
        for row in rows:
            status, digest, size, error = "FAILED", None, None, "render_export_interrupted"
            try:
                destination = Path(row["destination_path"])
                directory = destination.parent
                if (not destination.is_absolute() or not directory.is_dir() or directory.is_symlink()
                        or getattr(directory, "is_junction", lambda: False)()):
                    raise OSError("unsafe export directory")
                resolved = directory.resolve(strict=True)
                info = resolved.stat()
                identity = {"device": int(info.st_dev), "inode": int(info.st_ino)}
                if identity != json.loads(row["directory_identity_json"]):
                    raise OSError("export directory identity changed")
                artifact = self.artifacts.verify_ready(row["artifact_id"], row["project_id"])
                if destination.is_file() and not destination.is_symlink():
                    measured_size = 0
                    measured_hash = hashlib.sha256()
                    with destination.open("rb") as stream:
                        while chunk := stream.read(4 * 1024 * 1024):
                            measured_size += len(chunk)
                            measured_hash.update(chunk)
                    if measured_size == artifact["file_size"] and measured_hash.hexdigest() == artifact["sha256"]:
                        status, digest, size, error = "EXPORTED", artifact["sha256"], measured_size, None
            except Exception:
                # A fresh export selection and retry can recover from this state;
                # never trust the client path or mark a partial file as published.
                pass
            with closing(self.database.connect()) as connection:
                connection.execute("""UPDATE render_export_records SET status=?,output_sha256=?,output_size=?,
                    error_code=?,completed_at=? WHERE id=? AND status='PENDING'""",
                    (status, digest, size, error, utc_now(), row["id"]))
            if status == "EXPORTED":
                recovered += 1
            else:
                failed += 1
        return {"render_exports_recovered": recovered, "render_exports_interrupted": failed}

    def reconcile(self) -> dict[str, Any]:
        """Run before any worker may claim a Job; safe to call repeatedly."""
        job_report = self._reconcile_jobs()
        export_report = self._reconcile_render_exports()
        artifact_report = self.artifacts.reconcile_publications()
        inventory_findings = self._inventory_orphans(self._manifest_paths())
        for relative_path, finding_code in artifact_report["findings"]:
            self._record_finding(relative_path, finding_code)
        if artifact_report["startup_blocked"]:
            raise RuntimeError("Startup recovery cannot validate an existing READY artifact; worker claims remain disabled.")
        report = {**job_report, **export_report, **{key: value for key, value in artifact_report.items() if key != "findings"},
                  "inventory_findings": inventory_findings,
                  "open_findings": self._open_finding_count()}
        self.jobs._allow_claims_after_recovery()
        return report

    def _open_finding_count(self) -> int:
        with closing(self.database.connect()) as connection:
            return connection.execute("SELECT COUNT(*) FROM recovery_findings WHERE status='OPEN'").fetchone()[0]
