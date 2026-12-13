"""Read-only extraction of qualification frames and accepted lineage from one local Project."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from pathlib import Path

import av
import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interval-ms", type=int, default=500)
    args = parser.parse_args()
    root = Path(os.environ["LOCALAPPDATA"]) / "AutoDub-Local"
    db = root / "autodub.sqlite3"
    uri = db.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        project = args.project_id
        asset = connection.execute("""SELECT m.* FROM project_processing_sources s JOIN media_assets m
            ON m.project_id=s.project_id AND m.id=s.media_asset_id WHERE s.project_id=? AND m.deleted_at IS NULL""", (project,)).fetchone()
        if not asset or asset["status"] != "READY" or not asset["managed_artifact_id"]:
            raise SystemExit("active_source_not_ready")
        artifact = connection.execute("SELECT * FROM artifacts WHERE project_id=? AND id=? AND status='READY'", (project, asset["managed_artifact_id"])).fetchone()
        if not artifact: raise SystemExit("source_artifact_not_ready")
        source = root.joinpath(*Path(artifact["managed_relative_path"]).parts).resolve(strict=True)
        if not source.is_relative_to(root.resolve(strict=True)): raise SystemExit("source_path_outside_managed_root")
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""): digest.update(block)
        if digest.hexdigest() != artifact["sha256"] or source.stat().st_size != artifact["file_size"]:
            raise SystemExit("source_artifact_integrity_failed")
        transcript = connection.execute("""SELECT r.id,r.run_id,a.generation FROM project_active_transcript_revisions a
            JOIN transcript_revisions r ON r.project_id=a.project_id AND r.id=a.revision_id
            WHERE a.project_id=? AND r.status='ACCEPTED'""", (project,)).fetchone()
        if not transcript: raise SystemExit("accepted_transcript_missing")
        speech = [dict(row) for row in connection.execute("SELECT id AS segment_id,start_us,end_us,source_text AS text FROM segments WHERE project_id=? AND run_id=? ORDER BY position", (project, transcript["run_id"]))]
        translation = connection.execute("""SELECT r.id,r.fingerprint,a.generation FROM project_active_translation_revisions a
            JOIN translation_revisions r ON r.project_id=a.project_id AND r.id=a.revision_id
            WHERE a.project_id=? AND r.status='ACCEPTED'""", (project,)).fetchone()
        units = []
        if translation:
            units = [dict(row) for row in connection.execute("SELECT unit_id,position,source_segment_ids_json,start_us,end_us,source_text,final_text FROM translation_revision_units WHERE project_id=? AND revision_id=? ORDER BY position", (project, translation["id"]))]
        plans = [dict(row) for row in connection.execute("SELECT id,status,plan_sha256,plan_generation,conflict_count FROM sync_plans WHERE project_id=? ORDER BY plan_generation DESC", (project,))]
        active_sync = connection.execute("SELECT plan_id,generation FROM project_active_sync_plans WHERE project_id=?", (project,)).fetchone()
    finally:
        connection.close()

    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    frames_dir = output / "source-calibration-frames"
    frames_dir.mkdir(exist_ok=True)
    boundaries = sorted({max(0, int(segment[key])) for segment in speech for key in ("start_us", "end_us")})
    interval_us = args.interval_ms * 1000
    targets = set(range(0, 80_000_000, interval_us))
    targets.update(boundaries)
    records = []
    with av.open(str(source)) as container:
        video = next(stream for stream in container.streams if stream.type == "video")
        width = int(video.codec_context.width)
        height = int(video.codec_context.height)
        rotation = 0
        try: rotation = int(video.metadata.get("rotate", 0)) % 360
        except (TypeError, ValueError): pass
        origin = int((video.start_time or 0) * video.time_base * 1_000_000)
        target_list = sorted(targets)
        target_index = 0
        saved_time = set()
        for frame in container.decode(video):
            if frame.pts is None: continue
            pts_us = int(frame.pts * frame.time_base * 1_000_000) - origin
            while target_index < len(target_list) and target_list[target_index] <= pts_us:
                target = target_list[target_index]
                if pts_us >= 0 and target not in saved_time:
                    name = f"frame-{pts_us:010d}us.npy"
                    np.save(frames_dir / name, frame.to_ndarray(format="rgb24"), allow_pickle=False)
                    records.append({"filename": name, "pts_us": pts_us, "target_us": target,
                                    "frame_duration_us": int(frame.duration * frame.time_base * 1_000_000) if frame.duration else 33_333})
                    saved_time.add(target)
                target_index += 1
    manifest = {"qualification": "authorized read-only Project subtitle inspection; DRAFT SyncPlan; no output is production-approved",
        "source_sha256": artifact["sha256"], "source_size": artifact["file_size"], "source_display_geometry": {"width": height if rotation in (90,270) else width, "height": width if rotation in (90,270) else height, "rotation": rotation},
        "transcript_revision_id": transcript["id"], "transcript_run_id": transcript["run_id"], "transcript_generation": transcript["generation"],
        "speech_segments": speech, "translation_revision": dict(translation) if translation else None, "translation_units": units,
        "sync_plans": plans, "active_sync_plan": dict(active_sync) if active_sync else None,
        "sampling": {"interval_us": interval_us, "target_count": len(targets), "actual_saved_count": len(records), "pts_basis": "decoded-video-frame-presentation-timestamps-relative-to-stream-start"},
        "frames": records}
    (output / "source-qualification.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"source_sha256": artifact["sha256"], "display_geometry": manifest["source_display_geometry"],
        "speech_segments": len(speech), "translation_units": len(units), "sync_status": plans[0]["status"] if plans else None,
        "frames_saved": len(records), "output": str(output)}, ensure_ascii=False))


if __name__ == "__main__": main()
