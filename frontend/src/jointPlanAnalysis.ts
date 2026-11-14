export type JointPlanIssue = {
  code: string;
  severity: "blocking" | "warning";
  message: string;
  segment_ids: string[];
};

export type JointPlanSegment = {
  segment_id: string;
  position: number;
  artifact_id: string;
  source_start_us: number;
  source_end_us: number;
  source_window_end_us: number;
  rate_percent: number;
  measured_audio_duration_us: number;
  output_audio_start_us: number;
  output_audio_end_us: number;
  video_speed: number;
  signed_slack_us: number;
};

export function isSegmentActionableIssue(issue: JointPlanIssue): boolean {
  // These blockers describe feasibility/precision of the plan as a whole.
  // Their populated segment_ids identify the plan inputs, not faulty rows.
  return issue.segment_ids.length > 0
    && issue.code !== "joint_duration_deficit"
    && issue.code !== "coverage_precision_unverified";
}

export type JointSegmentAnalysis = JointPlanSegment & {
  available_duration_us: number;
  overflow_us: number;
  overlap: boolean;
  status: "pass" | "warning" | "error";
  reasons: string[];
};

export function analyzeJointSegment(
  segment: JointPlanSegment,
  issues: JointPlanIssue[],
): JointSegmentAnalysis {
  const relevant = issues.filter((issue) =>
    isSegmentActionableIssue(issue) && issue.segment_ids.includes(segment.segment_id)
  );
  const blocking = relevant.some((issue) => issue.severity === "blocking");
  const warning = relevant.some((issue) => issue.severity === "warning");
  return {
    ...segment,
    available_duration_us: Math.max(0, segment.measured_audio_duration_us + segment.signed_slack_us),
    overflow_us: Math.max(0, -segment.signed_slack_us),
    overlap: relevant.some((issue) => issue.code === "joint_overlap_unsafe"),
    status: blocking ? "error" : warning ? "warning" : "pass",
    reasons: relevant.map((issue) => issue.message),
  };
}
