import { useCallback, useEffect, useRef, useState } from "react";
import { cancelLocalJob, fetchProcessingSource, fetchProjectJobs, mediaStreamUrl, type ProjectJob } from "../api/media";
import { approveSubtitleReview, chooseRenderOutputDirectory, createDynamicSubtitleDraft, createRenderJob, createRenderPreview, createSubtitlePreparation, fetchRenderHistory, fetchRenderPreview, fetchRenderReadiness, fetchSubtitlePreparation, fetchSubtitleReview, openRenderExport, renderVideoUrl, renewRenderOutputDirectory, retryRenderExport, retryRenderJob, saveDynamicSubtitleDecisions, saveManualFixedSubtitleReview, type RenderHistoryItem, type RenderReadiness, type SubtitlePreparationResult, type SubtitleReviewState } from "../api/render";
import { belongsToCurrentRender } from "./renderState.js";

type OutputSelection = { selection_id: string; directory_name: string; expires_in_seconds: number; expires_at: number };
type Rectangle = { left: number; top: number; right: number; bottom: number };
type RenderWorkspaceState = { subtitleRect?: Rectangle; rectangleDirty?: boolean; subtitleMode?: "FIXED_REGION" | "DYNAMIC_REGION"; dynamicAccepted?: Record<string, boolean>; dynamicReviewed?: Record<string, boolean>; selectedDynamicEventId?: string; dynamicGeometry?: Record<string, Rectangle>; filename?: string; flip?: boolean; mute?: boolean; replace?: boolean; outputSelection?: OutputSelection; subtitlePrepMode?: "FIXED_REGION" | "DYNAMIC_REGION"; subtitlePrepJob?: { id: string; status: string } };

function readRenderWorkspaceState(projectId: string): RenderWorkspaceState {
  try {
    const value = JSON.parse(sessionStorage.getItem(`autodub:render-workspace:${projectId}`) ?? "{}") as RenderWorkspaceState;
    if (!value || typeof value !== "object") return {};
    return value;
  } catch { return {}; }
}

function defaultSubtitleRectangle(width: number, height: number): Rectangle {
  const portrait = height > width;
  const lines = portrait ? 2 : 1;
  const fontPx = Math.max(12, height * 0.042);
  const containerHeight = lines * fontPx * 1.24 + height * 0.016;
  const heightPercent = Math.min(17, containerHeight / height * 100);
  const centerY = 88;
  return { left: 5, top: centerY - heightPercent / 2, right: 95, bottom: centerY + heightPercent / 2 };
}

function codeLabel(code: string | null | undefined) {
  const labels: Record<string, string> = {
    sync_plan_missing: "Chưa có SyncPlan hoạt động.",
    render_sync_plan_not_active_approved: "Cần duyệt SyncPlan đang hoạt động.",
    render_sync_plan_conflicted_or_manifest_missing: "SyncPlan còn xung đột hoặc thiếu manifest.",
    render_sync_dependencies_stale: "Dữ liệu nguồn đã đổi; hãy kiểm tra lại SYNC.",
    render_dependency_validation_failed: "Không xác minh được toàn bộ đầu vào.",
    render_output_collision: "Tên file đã tồn tại. Hãy đổi tên hoặc chọn thư mục khác.",
    render_output_selection_expired: "Lựa chọn thư mục đã hết hạn. Hãy chọn lại.",
    render_output_selection_invalid: "Không thể xác minh lựa chọn thư mục trong phiên này. Hãy chọn lại để tiếp tục.",
    render_output_directory_changed: "Thư mục đã thay đổi kể từ lúc chọn. Hãy chọn lại để xác minh vị trí lưu.",
    render_output_selection_claimed: "Lựa chọn thư mục này đã được dùng cho một lần lưu khác. Hãy chọn lại.",
    picker_timeout: "Bộ chọn thư mục đã hết thời gian chờ. Hãy mở lại và chọn thư mục.",
    picker_already_open: "Cửa sổ chọn thư mục đang mở. Hoàn tất hoặc hủy cửa sổ hiện tại trước.",
    picker_foreground_denied: "Windows không cho phép đưa cửa sổ chọn thư mục lên trước. Hãy thử lại từ cửa sổ AutoDub đang hoạt động.",
    picker_failed: "Không thể mở cửa sổ chọn thư mục. Hãy thử lại.",
    render_encoded_audio_true_peak_exceeded: "Âm thanh vượt ngưỡng an toàn sau mã hóa. Hãy thử xuất lại.",
    render_frame_count_mismatch: "Số khung hình đầu ra không khớp với TimeMap đã duyệt.",
    job_already_active: "Đang có tác vụ xuất hoặc xem trước cho Project này.",
    render_output_insufficient_space: "Ổ đĩa đích không đủ dung lượng trống ước tính.",
    picker_unavailable: "Windows folder picker hiện không khả dụng.",
    render_export_missing: "Không tìm thấy file đã xuất ở thư mục đã chọn.",
    render_export_changed: "File đã xuất bị thay đổi; đã chặn mở file không còn nguyên vẹn.",
    subtitle_review_missing: "Cần tạo và duyệt vùng phụ đề trước khi xuất có thay phụ đề.",
    subtitle_review_stale: "Vùng phụ đề đã cũ; hãy kiểm tra lại vùng.",
    subtitle_review_dependencies_stale: "Nguồn, bản chép lời hoặc SyncPlan đã đổi; cần duyệt lại vùng phụ đề.",
    subtitle_review_revision_conflict: "Bản nháp phụ đề đã được thay đổi ở nơi khác. Hãy tải lại.",
    subtitle_review_approval_conflict: "Trạng thái duyệt phụ đề đã đổi. Hãy tải lại.",
    subtitle_mask_interval_invalid: "Khoảng che không hợp lệ hoặc nằm ngoài thời lượng video.",
    subtitle_caption_container_missing: "Cần xác nhận một vùng phụ đề dùng chung cho phần che và chữ tiếng Việt.",
    render_subtitle_caption_too_long: "Câu dịch chưa vừa vùng phụ đề. Hãy mở rộng vùng ngang trong lề an toàn rồi xác nhận lại.",
  };
  return code ? labels[code] ?? `Chưa sẵn sàng (${code}).` : "Sẵn sàng xuất theo SyncPlan đã duyệt.";
}

function encoderLabel(encoder: string) {
  return encoder === "h264_nvenc" ? "NVIDIA NVENC · GPU encoding" : encoder === "libx264" ? "libx264 · CPU encoding" : encoder;
}

function encoderFallbackReason(item: RenderHistoryItem) {
  try {
    const reason = (JSON.parse(item.verification_json) as { encoder_selection_reason?: string }).encoder_selection_reason;
    if (!reason?.startsWith("fallback_libx264:")) return "";
    const code = reason.slice("fallback_libx264:".length);
    return code === "nvenc_render_failed" ? "NVENC không hoàn tất; render đã chuyển một lần sang CPU." : "NVENC không khả dụng; render đã dùng CPU.";
  } catch { return ""; }
}

export function RenderPanel({ projectId, online, active = true, jobs, onJobMutation }: { projectId: string; online: boolean; active?: boolean; jobs: ProjectJob[]; onJobMutation?: () => void }) {
  const [restored] = useState(() => readRenderWorkspaceState(projectId));
  const [readiness, setReadiness] = useState<RenderReadiness | null>(null);
  const [history, setHistory] = useState<RenderHistoryItem[]>([]);
  const [dataState, setDataState] = useState<"initializing" | "loading" | "ready" | "empty" | "error">("initializing");
  const [subtitleReview, setSubtitleReview] = useState<SubtitleReviewState>({ draft: null, active: null });
  const [subtitleRect, setSubtitleRect] = useState<Rectangle>(restored.subtitleRect ?? { left: 5, top: 70, right: 95, bottom: 77 });
  const [rectangleDirty, setRectangleDirty] = useState(restored.rectangleDirty ?? false);
  const [subtitleMode, setSubtitleMode] = useState<"FIXED_REGION" | "DYNAMIC_REGION">(restored.subtitleMode ?? "FIXED_REGION");
  const [dynamicAccepted, setDynamicAccepted] = useState<Record<string, boolean>>(restored.dynamicAccepted ?? {});
  const [dynamicReviewed, setDynamicReviewed] = useState<Record<string, boolean>>(restored.dynamicReviewed ?? {});
  const [selectedDynamicEventId, setSelectedDynamicEventId] = useState(restored.selectedDynamicEventId ?? "");
  const [dynamicGeometry, setDynamicGeometry] = useState<Record<string, Rectangle>>(restored.dynamicGeometry ?? {});
  const [subtitlePrepMode, setSubtitlePrepMode] = useState<"FIXED_REGION" | "DYNAMIC_REGION">(restored.subtitlePrepMode ?? "FIXED_REGION");
  const dynamicDraftCreatedFor = useRef<string | null>(null);
  const [sourceAssetId, setSourceAssetId] = useState<string | null>(null);
  const [sourceVideoState, setSourceVideoState] = useState<"loading" | "ready" | "unavailable">("loading");
  const rectDragStart = useRef<{ kind: "fixed" | "dynamic"; eventId?: string; handle: "move" | "left" | "right";
    pointerX: number; pointerY: number; rect: Rectangle } | null>(null);
  const subtitleEditorRef = useRef<HTMLDivElement>(null);
  const defaultGeometryApplied = useRef(Boolean(restored.subtitleRect));
  const subtitleVideoRef = useRef<HTMLVideoElement>(null);
  const [filename, setFilename] = useState(restored.filename ?? "autodub-final.mp4");
  const [flip, setFlip] = useState(restored.flip ?? false);
  const [mute, setMute] = useState(restored.mute ?? false);
  const [replace, setReplace] = useState(restored.replace ?? false);
  const [outputSelection, setOutputSelection] = useState<OutputSelection | null>(restored.outputSelection ?? null);
  const [choosingFolder, setChoosingFolder] = useState(false);
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState("");
  const submissionLock = useRef(false);
  const pickerLock = useRef(false);
  const pendingFixedApproval = useRef<{ revision_id: string; lock_version: number; generation: number } | null>(null);
  const pendingDynamicApproval = useRef<{ digest: string; revision_id: string; lock_version: number; generation: number } | null>(null);
  const renderSubmissionKey = useRef<string | null>(null);
  const previewSubmissionKey = useRef<string | null>(null);
  const [statusMessage, setStatusMessage] = useState("");
  const [error, setError] = useState("");
  const [job, setJob] = useState<{ id: string; status: string; retry_available?: boolean; attempt?: { started_at?: string }; progress?: { phase?: string; fraction?: number } | null } | null>(null);
  const [previewJob, setPreviewJob] = useState<{ id: string; status: string; progress?: { phase?: string; fraction?: number } | null } | null>(null);
  const [previewArtifactId, setPreviewArtifactId] = useState<string | null>(null);
  const [subtitlePrepJob, setSubtitlePrepJob] = useState<{ id: string; status: string } | null>(restored.subtitlePrepJob ?? null);
  const [subtitlePrep, setSubtitlePrep] = useState<SubtitlePreparationResult | null>(null);
  const refreshGeneration = useRef(0);
  const hasRenderData = useRef(false);
  const statusLoadError = useRef(false);

  const refresh = useCallback(async () => {
    if (!online || !projectId) return;
    const generation = ++refreshGeneration.current;
    if (!hasRenderData.current) setDataState("loading");
    try {
      const [ready, runs, reviews] = await Promise.all([fetchRenderReadiness(projectId), fetchRenderHistory(projectId), fetchSubtitleReview(projectId)]);
      if (generation !== refreshGeneration.current) return;
      setReadiness(ready); setHistory(runs); setSubtitleReview(reviews);
      hasRenderData.current = true;
      if (statusLoadError.current) { statusLoadError.current = false; setError(""); }
      setDataState(runs.length ? "ready" : "empty");
      if (reviews.draft?.plan.detection_mode === "DYNAMIC_REGION" && !rectangleDirty) {
        const decisions = Object.fromEntries(reviews.draft.plan.calibration_metadata
          .filter(([key]) => key.startsWith("review_decision:"))
          .map(([key, value]) => [key.slice("review_decision:".length), value === "ACCEPT"]));
        setDynamicAccepted(decisions);
        setDynamicReviewed(Object.fromEntries(reviews.draft.plan.calibration_metadata
          .filter(([key]) => key.startsWith("review_decision:"))
          .map(([key]) => [key.slice("review_decision:".length), true])));
        setDynamicGeometry(Object.fromEntries(reviews.draft.plan.events.map((event) => {
          const xs = event.polygon.map((point) => point[0] / event.source_display_width * 100);
          const ys = event.polygon.map((point) => point[1] / event.source_display_height * 100);
          return [event.event_id, { left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) }];
        })));
        setSubtitleMode("DYNAMIC_REGION");
      } else if (reviews.draft?.plan.detection_mode === "FIXED_REGION" && !rectangleDirty) setSubtitleMode("FIXED_REGION");
      const current = reviews.draft ?? reviews.active;
      const mask = current?.plan.manual_mask_intervals?.[0];
      if (mask && current?.plan.source_display_width && current.plan.source_display_height && !rectangleDirty) {
        const xs = mask.polygon.map((point) => point[0] / current.plan.source_display_width * 100);
        const ys = mask.polygon.map((point) => point[1] / current.plan.source_display_height * 100);
        setSubtitleRect({ left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) });
        setRectangleDirty(false);
      }
    } catch (reason) {
      if (generation !== refreshGeneration.current) return;
      statusLoadError.current = true;
      setDataState("error");
      setError(reason instanceof Error ? reason.message : "render_status_failed");
    }
  }, [online, projectId, rectangleDirty]);

  useEffect(() => () => { refreshGeneration.current += 1; }, [projectId]);

  useEffect(() => { if (active) void refresh(); }, [active, refresh]);
  useEffect(() => {
    if (!active) return;
    const render = jobs.find((item) => item.kind === "video_render");
    const preview = jobs.find((item) => item.kind === "render_preview");
    const preparation = jobs.find((item) => item.kind === "subtitle_prepare");
    setJob(render ? { id: render.id, status: render.status, retry_available: render.retry_available,
      attempt: render.attempt ? { started_at: render.attempt.started_at ?? undefined } : undefined, progress: render.progress } : null);
    setPreviewJob(preview ? { id: preview.id, status: preview.status, progress: preview.progress } : null);
    setSubtitlePrepJob(preparation ? { id: preparation.id, status: preparation.status } : null);
    if (render && ["FAILED", "INTERRUPTED"].includes(render.status)) setError(render.error_code ?? "render_failed");
    if (preview && ["FAILED", "INTERRUPTED"].includes(preview.status)) setError(preview.error_code ?? "render_preview_failed");
  }, [active, jobs]);
  useEffect(() => {
    if (defaultGeometryApplied.current || rectangleDirty || !readiness?.source_width || !readiness.source_height) return;
    if ((subtitleReview.draft ?? subtitleReview.active)?.plan.manual_mask_intervals?.length) {
      defaultGeometryApplied.current = true;
      return;
    }
    setSubtitleRect(defaultSubtitleRectangle(readiness.source_width, readiness.source_height));
    defaultGeometryApplied.current = true;
  }, [readiness?.source_width, readiness?.source_height, rectangleDirty, subtitleReview]);
  useEffect(() => { setJob(null); setHistory([]); setReadiness(null); setSubtitleReview({ draft: null, active: null }); setDataState("initializing"); hasRenderData.current = false; statusLoadError.current = false; }, [projectId]);
  useEffect(() => {
    try {
      sessionStorage.setItem(`autodub:render-workspace:${projectId}`, JSON.stringify({ subtitleRect, rectangleDirty,
        subtitleMode, dynamicAccepted, dynamicReviewed, selectedDynamicEventId, dynamicGeometry, filename, flip, mute, replace,
        subtitlePrepMode, subtitlePrepJob,
        outputSelection: outputSelection ? { selection_id: outputSelection.selection_id, directory_name: outputSelection.directory_name,
          expires_in_seconds: outputSelection.expires_in_seconds, expires_at: outputSelection.expires_at } : null }));
    } catch { /* Workspace state remains in memory when browser storage is unavailable. */ }
  }, [projectId, subtitleRect, rectangleDirty, subtitleMode, dynamicAccepted, dynamicReviewed, selectedDynamicEventId,
      dynamicGeometry, filename, flip, mute, replace, outputSelection, subtitlePrepMode, subtitlePrepJob]);
  useEffect(() => { if (outputSelection) sessionStorage.setItem(`autodub:render-selection:${projectId}`, JSON.stringify({
    selection_id: outputSelection.selection_id, directory_name: outputSelection.directory_name,
    expires_in_seconds: outputSelection.expires_in_seconds, expires_at: outputSelection.expires_at }));
    else sessionStorage.removeItem(`autodub:render-selection:${projectId}`); }, [outputSelection, projectId]);
  useEffect(() => { if (!active) { subtitleVideoRef.current?.pause(); return; }
    let live = true;
    if (!sourceAssetId) setSourceVideoState("loading");
    void fetchProcessingSource(projectId).then((source) => { if (live) { setSourceAssetId(source.asset?.id ?? null); setSourceVideoState(source.asset ? "ready" : "unavailable"); } }).catch(() => { if (live) { setSourceAssetId(null); setSourceVideoState("unavailable"); } });
    return () => { live = false; subtitleVideoRef.current?.pause(); };
  }, [active, projectId]);
  useEffect(() => {
    if (!active || !previewJob || previewJob.status !== "READY") return;
    let live = true;
    void fetchRenderPreview(projectId, previewJob.id).then((result) => { if (live) { setPreviewArtifactId(result.artifact_id); setStatusMessage("Video xem trước đã sẵn sàng."); } }).catch(() => undefined);
    return () => { live = false; };
  }, [active, previewJob?.id, previewJob?.status, projectId]);
  useEffect(() => {
    if (!active || !history.some((item) => item.export_status === "PENDING")) return;
    const timer = window.setInterval(() => { void refresh(); }, 1000);
    return () => window.clearInterval(timer);
  }, [active, history, refresh]);
  useEffect(() => {
    if (!active || !subtitlePrepJob || subtitlePrepJob.status !== "READY" || subtitlePrep?.job.id === subtitlePrepJob.id) return;
    let live = true;
    void fetchSubtitlePreparation(projectId, subtitlePrepJob.id).then((result) => { if (live) setSubtitlePrep(result); })
      .catch((reason) => { if (live) setError(reason instanceof Error ? reason.message : "subtitle_preparation_failed"); });
    return () => { live = false; };
  }, [active, projectId, subtitlePrepJob?.id, subtitlePrepJob?.status, subtitlePrep?.job.id]);
  useEffect(() => {
    const existingDynamicDraft = subtitleReview.draft?.plan.detection_mode === "DYNAMIC_REGION";
    if (!active || !subtitlePrep?.result || subtitlePrep.job.status !== "READY"
        || subtitlePrep.result.detection_mode !== "DYNAMIC_REGION" || !readiness?.sync_plan_id
        || existingDynamicDraft || dynamicDraftCreatedFor.current === subtitlePrep.job.id) return;
    dynamicDraftCreatedFor.current = subtitlePrep.job.id;
    void createDynamicSubtitleDraft(projectId, readiness.sync_plan_id, subtitlePrep.job.id,
      subtitleReview.draft?.lock_version ?? 0).then(async () => { await refresh(); })
      .catch((reason) => { setError(reason instanceof Error ? reason.message : "subtitle_review_failed"); });
  }, [active, projectId, subtitlePrep, readiness?.sync_plan_id, subtitleReview.draft?.plan.detection_mode,
      subtitleReview.draft?.lock_version, refresh]);

  async function chooseFolder() {
    if (pickerLock.current || choosingFolder) return;
    pickerLock.current = true;
    setChoosingFolder(true); setBusy(true); setBusyAction("Đang mở cửa sổ chọn thư mục…"); setStatusMessage("Đang mở cửa sổ chọn thư mục…"); setError("");
    try { const selected = await chooseRenderOutputDirectory(projectId); setOutputSelection({ selection_id: selected.selection_id,
      directory_name: selected.directory_name, expires_in_seconds: selected.expires_in_seconds,
      expires_at: Date.now() + selected.expires_in_seconds * 1000 }); }
    catch (reason) {
      const message = reason instanceof Error ? reason.message : "picker_failed";
      if (message === "selection_cancelled") setStatusMessage(outputSelection ? "Đã giữ nguyên thư mục đã chọn." : "");
      else setError(message);
    }
    finally { pickerLock.current = false; setChoosingFolder(false); setBusy(false); setBusyAction(""); }
  }

  async function cancelSubtitlePreparation() {
    if (!subtitlePrepJob) return;
    setBusyAction("Đang hủy nhận diện phụ đề…"); setStatusMessage("Đang hủy nhận diện phụ đề…"); setError("");
    try { setSubtitlePrepJob(await cancelLocalJob(subtitlePrepJob.id, projectId)); onJobMutation?.(); setStatusMessage("Đã gửi yêu cầu hủy nhận diện."); }
    catch (reason) { setError(reason instanceof Error ? reason.message : "subtitle_preparation_cancel_failed"); setStatusMessage(""); }
    finally { setBusyAction(""); }
  }

  async function start() {
    if (!readiness?.ready || !readiness.sync_plan_id || !outputSelection || busy || submissionLock.current || renderActive || previewActive || (replace && !subtitleReview.active?.is_current)) return;
    submissionLock.current = true; setBusy(true); setBusyAction("Đang gửi yêu cầu xuất video…"); setStatusMessage("Đang xuất video…"); setError("");
    try {
      const projectJobs = await fetchProjectJobs(projectId, 100);
      const serverActive = projectJobs.items.find((item) => ["video_render", "render_preview"].includes(item.kind) && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(item.status));
      if (serverActive) {
        if (serverActive.kind === "video_render") setJob({ id: serverActive.id, status: serverActive.status, retry_available: serverActive.retry_available, attempt: serverActive.attempt ? { started_at: serverActive.attempt.started_at ?? undefined } : undefined, progress: serverActive.progress });
        else setPreviewJob({ id: serverActive.id, status: serverActive.status, progress: serverActive.progress });
        setStatusMessage("Đã khôi phục tác vụ đang chạy từ Project.");
        return;
      }
      let selected = outputSelection;
      if (selected.expires_at - Date.now() < 120_000) {
        setBusyAction("Đang xác minh lại thư mục lưu…");
        const renewed = await renewRenderOutputDirectory(projectId, selected.selection_id);
        selected = { selection_id: renewed.selection_id, directory_name: renewed.directory_name,
          expires_in_seconds: renewed.expires_in_seconds, expires_at: Date.now() + renewed.expires_in_seconds * 1000 };
        setOutputSelection(selected);
      }
      const key = renderSubmissionKey.current ??= crypto.randomUUID();
      const created = await createRenderJob(projectId, { sync_plan_id: readiness.sync_plan_id, output_directory_selection_id: selected.selection_id, filename, horizontal_flip: flip, mute_original_audio: mute, replace_subtitles: replace }, key);
      renderSubmissionKey.current = null;
      setOutputSelection(null);
      setJob(created); onJobMutation?.(); await refresh();
    } catch (reason) { onJobMutation?.(); setError(reason instanceof Error ? reason.message : "render_request_failed"); await refresh(); }
    finally { submissionLock.current = false; setBusy(false); setBusyAction(""); }
  }

  async function startPreview() {
    if (!readiness?.ready || !readiness.sync_plan_id || busy || submissionLock.current || renderActive || previewActive || (replace && !subtitleReview.active?.is_current)) return;
    submissionLock.current = true; setBusy(true); setBusyAction("Đang tạo video xem trước…"); setStatusMessage("Đang tạo video xem trước…"); setError(""); setPreviewArtifactId(null);
    try {
      const projectJobs = await fetchProjectJobs(projectId, 100);
      const serverActive = projectJobs.items.find((item) => ["video_render", "render_preview"].includes(item.kind) && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(item.status));
      if (serverActive) {
        if (serverActive.kind === "video_render") setJob({ id: serverActive.id, status: serverActive.status, retry_available: serverActive.retry_available, attempt: serverActive.attempt ? { started_at: serverActive.attempt.started_at ?? undefined } : undefined, progress: serverActive.progress });
        else setPreviewJob({ id: serverActive.id, status: serverActive.status, progress: serverActive.progress });
        setStatusMessage("Đã khôi phục tác vụ đang chạy từ Project.");
        return;
      }
      const key = previewSubmissionKey.current ??= crypto.randomUUID();
      setPreviewJob(await createRenderPreview(projectId, { sync_plan_id: readiness.sync_plan_id, horizontal_flip: flip, mute_original_audio: mute, replace_subtitles: replace }, key));
      previewSubmissionKey.current = null; onJobMutation?.();
    }
    catch (reason) { onJobMutation?.(); setError(reason instanceof Error ? reason.message : "render_preview_failed"); await refresh(); }
    finally { submissionLock.current = false; setBusy(false); setBusyAction(""); }
  }

  async function retryRender() {
    if (!job || !["FAILED", "INTERRUPTED"].includes(job.status)) return;
    setBusyAction("Đang thử xuất lại…"); setStatusMessage("Đang thử xuất lại…");
    try { setJob(await retryRenderJob(projectId, job.id, job.status as "FAILED" | "INTERRUPTED")); onJobMutation?.(); setError(""); }
    catch (reason) { onJobMutation?.(); setError(reason instanceof Error ? reason.message : "render_retry_failed"); }
    finally { setBusyAction(""); }
  }

  async function retryExport() {
    if (!current?.export_id || !outputSelection || busy) return;
    setBusy(true); setBusyAction("Đang lưu video…"); setStatusMessage("Đang lưu video…"); setError("");
    try {
      let selected = outputSelection;
      if (selected.expires_at - Date.now() < 120_000) {
        setBusyAction("Đang xác minh lại thư mục lưu…");
        const renewed = await renewRenderOutputDirectory(projectId, selected.selection_id);
        selected = { selection_id: renewed.selection_id, directory_name: renewed.directory_name,
          expires_in_seconds: renewed.expires_in_seconds, expires_at: Date.now() + renewed.expires_in_seconds * 1000 }; setOutputSelection(selected);
      }
      await retryRenderExport(projectId, current.export_id, selected.selection_id, filename); onJobMutation?.(); setOutputSelection(null); await refresh(); setStatusMessage("Đã lưu video thành công.");
    }
    catch (reason) { setError(reason instanceof Error ? reason.message : "render_export_retry_failed"); }
    finally { setBusy(false); setBusyAction(""); }
  }

  async function saveManualRegion() {
    if (!readiness?.ready || !readiness.sync_plan_id || busy) return;
    setBusy(true); setBusyAction("Đang xác nhận vùng che…"); setStatusMessage("Đang xác nhận vùng che…"); setError("");
    try {
      const draft = subtitleReview.draft;
      const mask = draft?.plan.detection_mode === "FIXED_REGION" ? draft.plan.manual_mask_intervals[0] : undefined;
      const xs = mask?.polygon.map((point) => point[0] / draft!.plan.source_display_width * 100) ?? [];
      const ys = mask?.polygon.map((point) => point[1] / draft!.plan.source_display_height * 100) ?? [];
      const matchesDraft = Boolean(draft?.lock_version && mask && Math.abs(Math.min(...xs) - subtitleRect.left) < 0.05
        && Math.abs(Math.min(...ys) - subtitleRect.top) < 0.05 && Math.abs(Math.max(...xs) - subtitleRect.right) < 0.05
        && Math.abs(Math.max(...ys) - subtitleRect.bottom) < 0.05);
      const saved = matchesDraft ? { revision_id: draft!.id, lock_version: draft!.lock_version! } : await saveManualFixedSubtitleReview(projectId, { sync_plan_id: readiness.sync_plan_id,
        expected_lock_version: draft?.lock_version ?? 0,
        rectangle: { left: subtitleRect.left / 100, top: subtitleRect.top / 100,
          right: subtitleRect.right / 100, bottom: subtitleRect.bottom / 100 } });
      pendingFixedApproval.current = { revision_id: saved.revision_id, lock_version: saved.lock_version ?? 1, generation: subtitleReview.active?.generation ?? 0 };
      await approveSubtitleReview(projectId, saved.revision_id, { expected_lock_version: saved.lock_version ?? 1,
        expected_active_generation: subtitleReview.active?.generation ?? 0 });
      pendingFixedApproval.current = null;
      await refresh();
      setRectangleDirty(false);
      setStatusMessage("Đã xác nhận vùng phụ đề. Bạn có thể xem trước hoặc xuất video.");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "subtitle_review_save_failed"); setStatusMessage(""); await refresh(); }
    finally { setBusy(false); setBusyAction(""); }
  }

  async function startSubtitlePreparation(mode: "FIXED_REGION" | "DYNAMIC_REGION") {
    if (!readiness?.sync_plan_id || !readiness.ready || busy) return;
    setBusy(true); setBusyAction("Đang nhận diện phụ đề…"); setStatusMessage("Đang nhận diện phụ đề…"); setError(""); setSubtitlePrep(null); setSubtitlePrepMode(mode);
    try { setSubtitlePrepJob(await createSubtitlePreparation(projectId, readiness.sync_plan_id, mode)); onJobMutation?.(); }
    catch (reason) { onJobMutation?.(); setError(reason instanceof Error ? reason.message : "subtitle_preparation_failed"); }
    finally { setBusy(false); setBusyAction(""); }
  }

  async function saveDynamicDecisions() {
    const draft = subtitleReview.draft;
    if (!draft?.lock_version || !readiness?.sync_plan_id || busy) return;
    setBusy(true); setError("");
    try {
      const decisions = draft.plan.events.map((event) => {
        const geometry = dynamicGeometry[event.event_id];
        const accepted = Boolean(dynamicAccepted[event.event_id]);
        const polygon = geometry ? [[geometry.left, geometry.top], [geometry.right, geometry.top], [geometry.right, geometry.bottom], [geometry.left, geometry.bottom]].map(([x, y]) => [x / 100 * event.source_display_width, y / 100 * event.source_display_height]) : undefined;
        return { event_id: event.event_id, decision: accepted ? "ACCEPT" as const : "REJECT" as const, ...(accepted && polygon ? { polygon } : {}), ...(accepted ? { translation_unit_ids: event.translation_unit_ids } : {}) };
      });
      setBusyAction("Đang xác nhận các nhóm phụ đề…"); setStatusMessage("Đang xác nhận các nhóm phụ đề…");
      const digest = JSON.stringify(decisions);
      const pending = pendingDynamicApproval.current;
      const saved = pending?.digest === digest ? { revision_id: pending.revision_id, lock_version: pending.lock_version } : await saveDynamicSubtitleDecisions(projectId, { sync_plan_id: readiness.sync_plan_id, expected_revision_id: draft.id, expected_lock_version: draft.lock_version, decisions });
      pendingDynamicApproval.current = { digest, revision_id: saved.revision_id, lock_version: saved.lock_version ?? draft.lock_version + 1, generation: subtitleReview.active?.generation ?? 0 };
      await approveSubtitleReview(projectId, saved.revision_id, { expected_lock_version: saved.lock_version ?? draft.lock_version + 1,
        expected_active_generation: subtitleReview.active?.generation ?? 0 });
      pendingDynamicApproval.current = null;
      await refresh();
      setRectangleDirty(false);
      setStatusMessage("Đã xác nhận vùng phụ đề. Bạn có thể xem trước hoặc xuất video.");
    } catch (reason) { setError(reason instanceof Error ? reason.message : "subtitle_dynamic_review_failed"); setStatusMessage(""); await refresh(); }
    finally { setBusy(false); setBusyAction(""); }
  }

  function beginRectanglePointer(event: React.PointerEvent<HTMLElement>, kind: "fixed" | "dynamic", handle: "move" | "left" | "right", eventId?: string) {
    event.preventDefault();
    event.stopPropagation();
    const rect = kind === "fixed" ? subtitleRect : (eventId ? dynamicGeometry[eventId] : undefined) ?? selectedDynamicGeometry;
    if (!rect) return;
    rectDragStart.current = { kind, eventId, handle, pointerX: event.clientX, pointerY: event.clientY, rect: { ...rect } };
    if (subtitleEditorRef.current) subtitleEditorRef.current.setPointerCapture(event.pointerId);
  }

  function rectanglePointer(event: React.PointerEvent<HTMLDivElement>, finishing = false) {
    const start = rectDragStart.current;
    if (!start) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    const dx = (event.clientX - start.pointerX) / bounds.width * 100;
    const dy = (event.clientY - start.pointerY) / bounds.height * 100;
    const prior = start.rect;
    const height = prior.bottom - prior.top;
    const centerX = (prior.left + prior.right) / 2;
    let next: Rectangle;
    if (start.handle === "move") {
      let top = Math.max(0, Math.min(100 - height, prior.top + dy));
      const centerY = top + height / 2;
      if (Math.abs(centerY - 50) <= 1.25) top = 50 - height / 2;
      next = { ...prior, top, bottom: top + height };
    } else {
      const priorWidth = prior.right - prior.left;
      const width = Math.max(35, Math.min(96, priorWidth + (start.handle === "left" ? -2 * dx : 2 * dx)));
      const boundedWidth = Math.min(width, 2 * Math.min(centerX, 100 - centerX));
      next = { ...prior, left: centerX - boundedWidth / 2, right: centerX + boundedWidth / 2 };
    }
    if (start.kind === "fixed") setSubtitleRect(next);
    else if (start.eventId) setDynamicGeometry((value) => ({ ...value, [start.eventId!]: next }));
    setRectangleDirty(true);
    if (finishing) rectDragStart.current = null;
  }

  const current = history[0];
  const renderActive = job && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status);
  const previewActive = previewJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(previewJob.status);
  const exportAwaitingConfirmation = job?.status === "READY" && (current?.job_id !== job.id || current.export_status === "PENDING");
  const renderVerifying = job?.status === "RUNNING" && job.progress?.phase === "verify_encoded_output";
  const renderJobLabel = renderActive
    ? renderVerifying ? "Đang kiểm tra thành phẩm..." : "Đang xuất video..."
    : exportAwaitingConfirmation ? "Đang lưu video..."
    : job?.status === "READY" && current?.job_id === job.id && current.export_status === "EXPORTED" ? "Đã lưu thành phẩm"
    : job?.status === "FAILED" || job?.status === "INTERRUPTED" ? "Xuất video thất bại"
    : job?.status === "CANCELLED" ? "Đã hủy xuất video"
    : job?.status === "QUEUED" ? "Đang chờ xuất video..." : "";
  useEffect(() => {
    if (!active || !online || !exportAwaitingConfirmation) return;
    let stopped = false;
    const pollExport = async () => {
      try { const next = await fetchRenderHistory(projectId); if (!stopped) setHistory(next); }
      catch { /* Keep the verified artifact status visible; the next poll can recover. */ }
    };
    const timer = window.setInterval(() => void pollExport(), 1000);
    void pollExport();
    return () => { stopped = true; window.clearInterval(timer); };
  }, [active, online, exportAwaitingConfirmation, projectId]);
  useEffect(() => {
    if (renderActive) setStatusMessage(renderVerifying ? "Đang kiểm tra thành phẩm..." : "Đang xuất video...");
    else if (exportAwaitingConfirmation) setStatusMessage("Đang lưu video...");
    else if (job?.status === "READY" && current?.job_id === job.id && current.export_status === "EXPORTED") setStatusMessage("Đã lưu thành phẩm.");
    else if (job && ["FAILED", "INTERRUPTED", "CANCELLED"].includes(job.status)
      || (belongsToCurrentRender(current, job) && ["FAILED", "MISSING"].includes(current.export_status ?? ""))) setStatusMessage("");
  }, [renderActive, renderVerifying, exportAwaitingConfirmation, job, current?.job_id, current?.export_status]);
  const preparationActive = subtitlePrepJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(subtitlePrepJob.status);
  const dynamicDecisionCount = subtitleReview.draft?.plan.events.filter((event) => dynamicReviewed[event.event_id]).length ?? 0;
  const selectedDynamicEvent = subtitleReview.draft?.plan.events.find((event) => event.event_id === selectedDynamicEventId) ?? null;
  const selectedDynamicGeometry = selectedDynamicEvent ? dynamicGeometry[selectedDynamicEvent.event_id] ?? (() => { const xs = selectedDynamicEvent.polygon.map((point) => point[0] / selectedDynamicEvent.source_display_width * 100); const ys = selectedDynamicEvent.polygon.map((point) => point[1] / selectedDynamicEvent.source_display_height * 100); return { left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) }; })() : null;
  const subtitleControls = replace ? <div className="render-subtitle-notice">
    <div className="render-subtitle-modes">
      <button type="button" className={subtitleMode === "FIXED_REGION" ? "is-selected" : ""} onClick={() => setSubtitleMode("FIXED_REGION")}>Phụ đề vị trí cố định</button>
      <button type="button" className={subtitleMode === "DYNAMIC_REGION" ? "is-selected" : ""} onClick={() => setSubtitleMode("DYNAMIC_REGION")}>Phụ đề thay đổi vị trí</button>
    </div>
    {subtitleMode === "FIXED_REGION" ? <>
      <p>Kéo vùng phụ đề lên hoặc xuống. Chiều ngang luôn căn giữa; kéo hai cạnh để đổi độ rộng đối xứng.</p>
      {sourceAssetId && readiness?.source_width && readiness.source_height ? <div ref={subtitleEditorRef} className="render-mask-editor" style={{ aspectRatio: `${readiness.source_width} / ${readiness.source_height}`, width: `min(100%, calc(42vh * ${readiness.source_width} / ${readiness.source_height}))`, marginInline: "auto" }}
        onPointerMove={rectanglePointer} onPointerUp={(event) => rectanglePointer(event, true)} onPointerCancel={(event) => rectanglePointer(event, true)}>
        <video ref={subtitleVideoRef} controls preload="metadata" src={mediaStreamUrl(projectId, sourceAssetId)} onLoadedMetadata={() => setSourceVideoState("ready")} onError={() => setSourceVideoState("unavailable")} />
        <div className="subtitle-center-guide" aria-hidden="true" /><div className="subtitle-safe-guides" aria-hidden="true"><i /><i /></div>
        <div className="render-mask-rectangle is-interactive" role="group" aria-label="Vùng che và phụ đề tiếng Việt" style={{ left: `${subtitleRect.left}%`, top: `${subtitleRect.top}%`, width: `${subtitleRect.right - subtitleRect.left}%`, height: `${subtitleRect.bottom - subtitleRect.top}%` }}
          onPointerDown={(event) => beginRectanglePointer(event, "fixed", "move")}>
          <span className="subtitle-caption-preview">{readiness.source_height > readiness.source_width ? <>Aa<br />Aa</> : "Aa"}</span>
          <button type="button" className="geometry-width-handle geometry-width-left" aria-label="Kéo để đổi chiều rộng đối xứng" onPointerDown={(event) => beginRectanglePointer(event, "fixed", "left")} />
          <button type="button" className="geometry-width-handle geometry-width-right" aria-label="Kéo để đổi chiều rộng đối xứng" onPointerDown={(event) => beginRectanglePointer(event, "fixed", "right")} />
        </div>
      </div> : <p className="render-status render-status-warn">{sourceVideoState === "loading" ? "Đang chuẩn bị trình chỉnh vùng phụ đề…" : "Video nguồn không khả dụng."}</p>}
      {sourceVideoState === "loading" && sourceAssetId ? <p className="render-status" role="status">Đang tải video nguồn…</p> : null}
      <div className="render-subtitle-actions"><button type="button" className="secondary-button" onClick={() => { const centered = defaultSubtitleRectangle(readiness?.source_width ?? 1920, readiness?.source_height ?? 1080); setSubtitleRect({ ...centered, top: subtitleRect.top, bottom: subtitleRect.bottom }); setRectangleDirty(true); }}>Căn giữa</button><span>{readiness?.source_height && readiness?.source_width && readiness.source_height > readiness.source_width ? "Video dọc · tối đa 2 dòng" : "Video ngang · 1 dòng"} · chiều cao tự động, không thể kéo méo</span></div>
      <div className="render-subtitle-actions"><button type="button" disabled={!online || busy || !readiness?.ready || Boolean(preparationActive)} onClick={() => void startSubtitlePreparation("FIXED_REGION")}>Phân tích mẫu OCR (tùy chọn)</button>
        {preparationActive ? <button type="button" onClick={() => void cancelSubtitlePreparation()}>Hủy phân tích</button> : null}
        <span>{subtitlePrepJob ? `${subtitlePrepJob.status}${subtitlePrep?.result ? ` · ${subtitlePrep.result.sampled_frame_count} khung, ${subtitlePrep.result.observations.length} quan sát` : ""}` : "Manual Fixed không cần OCR runtime."}</span>
      </div>
      {subtitlePrep?.result?.fixed_calibration ? <p className="render-status">Đã phân tích {subtitlePrep.result.sampled_frame_count} khung. Hãy kiểm tra gợi ý trên video.</p> : null}
      <div className="render-subtitle-actions"><button type="button" disabled={!online || busy || !readiness?.ready || subtitleRect.left >= subtitleRect.right || subtitleRect.top >= subtitleRect.bottom || sourceVideoState !== "ready"} onClick={() => void saveManualRegion()}>{busyAction === "Đang xác nhận vùng che…" ? "◌ Đang xác nhận…" : "Xác nhận vùng che"}</button>
        {subtitleReview.active?.is_current && subtitleReview.draft == null ? <span className="render-status-success">Đã xác nhận vùng phụ đề.</span> : null}</div>
    </> : <>
      <p>Hệ thống nhóm sự kiện theo vị trí, thời gian và transcript. Mỗi candidate phải được chấp nhận hoặc loại bỏ rõ ràng; không tự duyệt.</p>
      {sourceAssetId ? <div ref={subtitleEditorRef} className="render-mask-editor" style={{ aspectRatio: readiness?.source_width && readiness.source_height ? `${readiness.source_width} / ${readiness.source_height}` : undefined, width: readiness?.source_width && readiness.source_height ? `min(100%, calc(42vh * ${readiness.source_width} / ${readiness.source_height}))` : undefined, marginInline: "auto" }} onPointerMove={rectanglePointer} onPointerUp={(event) => rectanglePointer(event, true)} onPointerCancel={(event) => rectanglePointer(event, true)}><video ref={subtitleVideoRef} controls preload="metadata" src={mediaStreamUrl(projectId, sourceAssetId)} onLoadedMetadata={() => setSourceVideoState("ready")} onError={() => setSourceVideoState("unavailable")} />{selectedDynamicGeometry ? <><div className="subtitle-center-guide" aria-hidden="true" /><div className="subtitle-safe-guides" aria-hidden="true"><i /><i /></div><div className="render-mask-rectangle is-interactive" role="group" aria-label="Vùng phụ đề của sự kiện" style={{ left: `${selectedDynamicGeometry.left}%`, top: `${selectedDynamicGeometry.top}%`, width: `${selectedDynamicGeometry.right - selectedDynamicGeometry.left}%`, height: `${selectedDynamicGeometry.bottom - selectedDynamicGeometry.top}%` }} onPointerDown={(event) => beginRectanglePointer(event, "dynamic", "move", selectedDynamicEvent?.event_id)}><span className="subtitle-caption-preview">{readiness?.source_height && readiness.source_width && readiness.source_height > readiness.source_width ? <>Aa<br />Aa</> : "Aa"}</span><button type="button" className="geometry-width-handle geometry-width-left" aria-label="Kéo để đổi chiều rộng đối xứng" onPointerDown={(event) => beginRectanglePointer(event, "dynamic", "left", selectedDynamicEvent?.event_id)} /><button type="button" className="geometry-width-handle geometry-width-right" aria-label="Kéo để đổi chiều rộng đối xứng" onPointerDown={(event) => beginRectanglePointer(event, "dynamic", "right", selectedDynamicEvent?.event_id)} /></div></> : null}</div> : <p className="render-status render-status-warn">{sourceVideoState === "loading" ? "Đang chuẩn bị trình chỉnh vùng phụ đề…" : "Video nguồn không khả dụng."}</p>}
      <div className="render-subtitle-actions"><button type="button" disabled={!online || busy || !readiness?.ready || Boolean(preparationActive)} onClick={() => void startSubtitlePreparation("DYNAMIC_REGION")}>Phân tích sự kiện phụ đề</button>
        {preparationActive ? <button type="button" onClick={() => void cancelSubtitlePreparation()}>Hủy phân tích</button> : null}
        <span>{preparationActive ? "Đang nhận diện phụ đề…" : subtitlePrepJob?.status ?? "Chưa chạy"}</span></div>
      {(subtitleReview.draft?.plan.events ?? []).map((event) => {
        return <details className="render-dynamic-event" key={event.event_id}><summary>{(event.source_start_us / 1e6).toFixed(2)}–{(event.source_end_us / 1e6).toFixed(2)} giây · {dynamicReviewed[event.event_id] ? (dynamicAccepted[event.event_id] ? "Đã chấp nhận" : "Đã loại bỏ") : "Cần kiểm tra"}</summary>
          <p>{event.recognized_source_text}</p>
          <button type="button" onClick={() => { setSelectedDynamicEventId(event.event_id); if (subtitleVideoRef.current) { subtitleVideoRef.current.currentTime = event.source_start_us / 1e6; subtitleVideoRef.current.pause(); } }}>Xem vị trí trên video</button>
          <button type="button" className={dynamicAccepted[event.event_id] ? "is-selected" : ""} onClick={() => { setRectangleDirty(true); setDynamicAccepted((value) => ({ ...value, [event.event_id]: true })); setDynamicReviewed((value) => ({ ...value, [event.event_id]: true })); }}>Chấp nhận</button>
          <button type="button" className={dynamicReviewed[event.event_id] && !dynamicAccepted[event.event_id] ? "is-selected" : ""} onClick={() => { setRectangleDirty(true); setDynamicAccepted((value) => ({ ...value, [event.event_id]: false })); setDynamicReviewed((value) => ({ ...value, [event.event_id]: true })); }}>Loại bỏ</button>
          <p>Translation Units: {event.translation_unit_ids.join(", ") || "chưa ghép được; cần loại candidate này"}</p>
          <p className="render-status">{selectedDynamicEventId === event.event_id ? "Vùng được hiển thị bên trên. Kéo dọc để định vị; kéo cạnh để đổi độ rộng đối xứng." : "Chọn sự kiện để xem và chỉnh vùng trên video."}</p>
        </details>;
      })}
      {subtitleReview.draft?.plan.events.length ? <div className="render-subtitle-actions"><span>{dynamicDecisionCount}/{subtitleReview.draft.plan.events.length} nhóm đã kiểm tra · {Math.max(0, subtitleReview.draft.plan.events.length - dynamicDecisionCount)} còn lại</span><button type="button" disabled={!online || busy || dynamicDecisionCount < subtitleReview.draft.plan.events.length} onClick={() => void saveDynamicDecisions()}>{busyAction === "Đang xác nhận các nhóm phụ đề…" ? "◌ Đang xác nhận…" : "Xác nhận vùng che"}</button></div> : null}
    </>}
    <span className="render-status">{rectangleDirty && subtitleReview.active?.is_current ? "Bạn đã thay đổi vùng che. Hãy xác nhận lại trước khi xem trước hoặc xuất." : subtitleReview.active?.is_current ? "Vùng che đã được xác nhận." : subtitleReview.draft ? "Còn thay đổi vùng che chưa được xác nhận." : "Chưa xác nhận vùng che."}</span>
  </div> : null;
  return <div className="render-workspace">
    <section className="render-card"><header><div><p className="eyebrow">THIẾT LẬP XUẤT</p><h3>Hậu kỳ và lưu video</h3></div><span className={`status-chip ${readiness?.ready ? "" : "status-muted"}`}>{readiness === null ? "ĐANG KIỂM TRA" : readiness.ready ? "SẴN SÀNG" : "CHƯA SẴN SÀNG"}</span></header>
      <fieldset className="render-option-group"><legend>Hậu kỳ</legend>
        <label className="render-check"><input type="checkbox" checked={flip} onChange={(event) => setFlip(event.target.checked)} /><span>Lật ngang</span></label>
        <label className="render-check"><input type="checkbox" checked={mute} onChange={(event) => setMute(event.target.checked)} /><span>Tắt âm thanh gốc</span><small title="Chỉ giữ giọng Việt">Chỉ giữ giọng Việt</small></label>
        <label className="render-check"><input type="checkbox" checked={replace} onChange={(event) => { setReplace(event.target.checked); setStatusMessage(event.target.checked ? "Đang chuẩn bị vùng phụ đề…" : ""); if (event.target.checked && !subtitleReview.active?.is_current) setSubtitleMode("FIXED_REGION"); }} /><span>Thay phụ đề</span></label>
      </fieldset>
      {replace ? <h4 className="render-group-title">Phụ đề</h4> : null}
      {subtitleControls}
      <h4 className="render-group-title">Lưu video</h4>
      <label className="render-field">Tên file đầu ra<input value={filename} onChange={(event) => setFilename(event.target.value)} maxLength={180} /></label>
      <div className="render-output-directory"><button type="button" disabled={!online || choosingFolder || busy} onClick={() => void chooseFolder()}>{choosingFolder ? "◌ Đang mở Windows picker…" : "Chọn thư mục lưu"}</button><span>{outputSelection?.directory_name ?? "Chưa chọn thư mục"}</span>{outputSelection ? <small>Lựa chọn có hiệu lực {Math.floor(outputSelection.expires_in_seconds / 60)} phút và chỉ dùng cho Project này.</small> : null}</div>
      <div className="render-facts"><div><span>Nguồn</span><strong>{readiness?.source_width && readiness.source_height ? `${readiness.source_width} × ${readiness.source_height}` : "—"}</strong></div><div><span>Thời lượng dự kiến</span><strong>{readiness?.planned_duration_us == null ? "—" : `${(readiness.planned_duration_us / 1e6).toFixed(2)} s`}</strong></div><div><span>Định dạng</span><strong>MP4 · H.264 + AAC</strong></div><div><span>Encoder lần chạy tiếp theo</span><strong>Tự động · Ưu tiên NVIDIA NVENC</strong></div></div>
      <p className={readiness?.ready ? "render-status" : "render-status render-status-warn"} role="status">{dataState === "initializing" || dataState === "loading" ? "Đang kiểm tra video nguồn và SyncPlan…" : dataState === "error" ? "Chưa tải được trạng thái xuất video. Dữ liệu đã tải trước đó vẫn được giữ." : readiness === null ? "Trạng thái xuất chưa sẵn sàng." : codeLabel(readiness.code)}</p>
      {dataState === "error" ? <button type="button" className="secondary-button" disabled={!online} onClick={() => void refresh()}>Thử tải lại</button> : null}
      <div className="render-sticky-actions"><button type="button" className="primary-button" aria-busy={Boolean(busy || renderActive || exportAwaitingConfirmation)} disabled={!online || busy || !readiness?.ready || !outputSelection || renderActive || exportAwaitingConfirmation || previewActive || (replace && !subtitleReview.active?.is_current)} onClick={() => void start()}>{busyAction === "Đang gửi yêu cầu xuất video…" || renderActive ? renderVerifying ? "Đang kiểm tra thành phẩm..." : "Đang xuất video..." : exportAwaitingConfirmation ? "Đang lưu video..." : job?.status === "READY" && current?.job_id === job.id && current.export_status === "EXPORTED" ? "Đã lưu thành phẩm" : "Xuất video"}</button>{renderActive ? <button type="button" onClick={() => { setBusyAction("Đang hủy tác vụ xuất…"); void cancelLocalJob(job!.id, projectId).then((value) => { setJob((previous) => previous ? { ...previous, status: value.status } : previous); onJobMutation?.(); setBusyAction(""); }).catch((reason) => { onJobMutation?.(); setError(reason instanceof Error ? reason.message : "render_cancel_failed"); setBusyAction(""); }); }}>Hủy xuất</button> : null}<button type="button" disabled={busy} onClick={() => void refresh()}>Làm mới</button></div>
      {!outputSelection ? <small className="render-action-hint">Chọn thư mục lưu trước khi xuất.</small> : null}
      {replace && !subtitleReview.active?.is_current ? <small className="render-action-hint">Cần xác nhận vùng phụ đề trước khi xem trước hoặc xuất.</small> : null}
      <div className="render-actions"><button type="button" className="secondary-button" disabled={!online || busy || !readiness?.ready || renderActive || previewActive || (replace && !subtitleReview.active?.is_current)} onClick={() => void startPreview()}>{busyAction === "Đang tạo video xem trước…" || previewActive ? "◌ Đang tạo xem trước…" : "Xem trước tối đa 10 giây"}</button>{previewActive ? <button type="button" onClick={() => { setBusyAction("Đang hủy video xem trước…"); void cancelLocalJob(previewJob!.id, projectId).then(setPreviewJob).then(() => onJobMutation?.()).catch(() => onJobMutation?.()).finally(() => setBusyAction("")); }}>Hủy xem trước</button> : null}</div>
      {busyAction ? <p className="render-status render-status-busy" role="status" aria-live="polite">{busyAction}</p> : null}
      {statusMessage ? <p className="render-status render-status-success" role="status" aria-live="polite">{statusMessage}</p> : null}
      {previewArtifactId ? <video className="render-result-video" controls preload="metadata" src={renderVideoUrl(projectId, previewArtifactId)} /> : null}
      {job ? <div className="render-job" role="status"><strong>{renderJobLabel || (job.status === "READY" ? "Đã xác minh thành phẩm" : job.status)}</strong><span>{job.progress?.phase ?? "Render Job"}{job.attempt?.started_at && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status) ? ` · ${Math.max(0, Math.floor((Date.now() - Date.parse(job.attempt.started_at)) / 1000))} giây` : ""}</span>{job.progress?.fraction != null ? <progress max={1} value={job.progress.fraction} /> : null}{job.retry_available ? <button type="button" onClick={() => void retryRender()}>Thử render lại</button> : null}</div> : null}
      {error ? <details className="render-error" open><summary>Thao tác chưa hoàn tất</summary><p role="alert">{codeLabel(error)}</p><small>Mã kỹ thuật: {error}</small></details> : null}
    </section>
    <section className="render-card render-history"><header><div><p className="eyebrow">OUTPUT HISTORY</p><h3>Lịch sử xuất</h3></div><span>{history.length} bản</span></header>
      {current ? <><div className="render-result-facts"><strong>{encoderLabel(current.encoder)} · {current.width} × {current.height}</strong>{encoderFallbackReason(current) ? <span role="status">{encoderFallbackReason(current)}</span> : null}<span>{new Date(current.completed_at).toLocaleString("vi-VN")}</span><span>{(current.output_size / 1024 / 1024).toFixed(1)} MB · {current.output_sha256.slice(0, 12)}…</span><span>{current.export_status === "EXPORTED" ? `Đã lưu: ${current.export_path}` : current.export_status === "PENDING" ? "Đang sao chép tới thư mục đã chọn…" : current.export_status === "MISSING" ? "File đã xuất không còn ở vị trí đã lưu." : current.export_status === "FAILED" ? `Xuất file thất bại (${current.export_error_code ?? "unknown"}); artifact đã xác minh vẫn được giữ.` : "Không có trạng thái export."}</span></div>{["FAILED", "MISSING"].includes(current.export_status ?? "") && current.export_id ? <div className="render-actions"><button type="button" disabled={!online || choosingFolder || busy} onClick={() => void chooseFolder()}>Chọn nơi thử xuất lại</button>{outputSelection ? <button type="button" disabled={busy} onClick={() => void retryExport()}>Sao chép lại artifact đã xác minh</button> : null}</div> : null}<video className="render-result-video" controls preload="metadata" src={renderVideoUrl(projectId, current.artifact_id)} /><a className="render-download" href={`${renderVideoUrl(projectId, current.artifact_id)}?download=true`}>Tải artifact đã xác minh</a>{current.export_status === "EXPORTED" && current.export_id ? <div className="render-actions"><button type="button" onClick={() => void openRenderExport(projectId, current.export_id!).catch((reason) => setError(reason instanceof Error ? reason.message : "render_export_open_failed"))}>Mở video</button><button type="button" onClick={() => void openRenderExport(projectId, current.export_id!, true).catch((reason) => setError(reason instanceof Error ? reason.message : "render_export_open_failed"))}>Mở thư mục</button></div> : null}</> : <p className="empty-inline">{dataState === "loading" || dataState === "initializing" ? "Đang tải lịch sử thành phẩm…" : dataState === "error" ? "Không thể tải lịch sử thành phẩm. Hãy thử tải lại." : "Chưa có thành phẩm đã xác minh."}</p>}
      {history.slice(1).map((item) => <div className="render-history-row" key={item.id}><strong>{item.export_filename ?? `${item.width} × ${item.height}`} · {encoderLabel(item.encoder)}</strong><span>{new Date(item.completed_at).toLocaleString("vi-VN")} · {item.export_status ?? "—"}</span>{encoderFallbackReason(item) ? <small>{encoderFallbackReason(item)}</small> : null}{item.export_status === "EXPORTED" && item.export_id ? <><button type="button" onClick={() => void openRenderExport(projectId, item.export_id!).catch((reason) => setError(reason instanceof Error ? reason.message : "render_export_open_failed"))}>Mở video</button><button type="button" onClick={() => void openRenderExport(projectId, item.export_id!, true).catch((reason) => setError(reason instanceof Error ? reason.message : "render_export_open_failed"))}>Mở thư mục</button></> : null}<a href={renderVideoUrl(projectId, item.artifact_id)}>Mở artifact</a></div>)}
    </section>
  </div>;
}
