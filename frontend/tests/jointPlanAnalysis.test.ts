import assert from "node:assert/strict";
import test from "node:test";
import { analyzeJointSegment, type JointPlanSegment } from "../src/jointPlanAnalysis.ts";

const row: JointPlanSegment = {
  segment_id: "segment-1",
  position: 0,
  artifact_id: "artifact-current",
  source_start_us: 1_000_000,
  source_end_us: 1_500_000,
  source_window_end_us: 2_000_000,
  rate_percent: 22,
  measured_audio_duration_us: 1_100_000,
  output_audio_start_us: 1_000_000,
  output_audio_end_us: 2_100_000,
  video_speed: 0.8,
  signed_slack_us: -100_000,
};

test("joint Segment analysis derives measured availability and blocker details", () => {
  const result = analyzeJointSegment(row, [{
    code: "joint_overlap_unsafe",
    severity: "blocking",
    message: "Overlapping source dialogue cannot be slowed safely by this planner.",
    segment_ids: [row.segment_id],
  }]);
  assert.equal(result.available_duration_us, 1_000_000);
  assert.equal(result.overflow_us, 100_000);
  assert.equal(result.overlap, true);
  assert.equal(result.status, "error");
  assert.equal(result.artifact_id, "artifact-current");
  assert.equal(result.rate_percent, 22);
  assert.match(result.reasons[0], /Overlapping source dialogue/);
});

test("joint Segment with positive measured slack remains valid without invented reason", () => {
  const result = analyzeJointSegment({ ...row, signed_slack_us: 75_000 }, []);
  assert.equal(result.available_duration_us, 1_175_000);
  assert.equal(result.overflow_us, 0);
  assert.equal(result.overlap, false);
  assert.equal(result.status, "pass");
  assert.deepEqual(result.reasons, []);
});

test("plan-wide feasibility blockers do not mark every listed Segment as faulty", () => {
  const result = analyzeJointSegment(row, [{
    code: "joint_duration_deficit",
    severity: "blocking",
    message: "No measured TTS rate and video speed combination satisfies coverage.",
    segment_ids: [row.segment_id, "segment-2"],
  }]);
  assert.equal(result.status, "pass");
  assert.deepEqual(result.reasons, []);
});
