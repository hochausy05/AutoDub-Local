import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { fetchBackendHealth, type BackendHealth } from "../api/health";
import { createProjectWithVideo, deleteProject as deleteProjectApi, fetchProjects, preflightProjectVideo, type Project, type VideoPreflight } from "../api/projects";
import { establishSession } from "../api/session";
import { TTSPanel } from "./TTSPanel";
import { SyncPanel } from "./SyncPanel";
import { RenderPanel } from "./RenderPanel";
import { HubErrorBoundary } from "./HubErrorBoundary";
import { acceptOriginalTranslation, acceptTranscriptRevision, acceptTranslationDraft, cancelLocalJob, chooseSource, createASRJob, createLocalTranslationJob, createTranscriptDraft, createTranslationDraft, deleteMedia, fetchLocalTranslationStatus, fetchProjectJobs, fetchTranslationEditor, fetchTranslationRun, fetchTranslationRuns, fetchASRModels, fetchASRRun, fetchASRRuns, fetchMedia, fetchProcessingSource, fetchTranscriptRevisions, importSelected, mediaStreamUrl, relinkMedia, retryLocalJob, saveTranscriptDraft, saveTranslationDraft, selectProcessingSource, type ASRJob, type ASRRun, type ImportJob, type LocalTranslationStatus, type MediaAsset, type ProcessingSource, type ProjectJob, type ProjectJobSummary, type TranscriptRevision, type TranslationEditorState, type TranslationRevisionUnit, type TranslationRun } from "../api/media";

type Connection =
  | { state: "checking"; message: string; health: null }
  | { state: "online"; message: string; health: BackendHealth }
  | { state: "offline"; message: string; health: null };

function asrPhaseLabel(phase?: string) {
  if (phase === "extracting_audio") return "Đang chuẩn bị video";
  if (phase === "loading_model") return "Đang chuẩn bị dữ liệu nhận diện";
  if (phase === "transcribing") return "Đang nhận diện lời thoại";
  if (phase === "publishing_transcript") return "Đang lưu kết quả";
  return phase ? "Đang xử lý" : "";
}

function asrFailureLabel(code?: string | null) {
  const messages: Record<string, string> = {
    asr_inference_failed: "Không thể hoàn tất nhận diện. Kết quả cũ vẫn được giữ; xem nhật ký chẩn đoán cục bộ để biết chi tiết.",
    model_download_failed: "Không tải được dữ liệu nhận diện. Kiểm tra kết nối Internet rồi thử lại.",
    insufficient_model_disk_space: "Không đủ dung lượng trống để tải dữ liệu nhận diện.",
    no_audio_stream: "Video không có âm thanh để nhận diện.",
    asset_unavailable: "Không tìm thấy video nguồn. Chọn lại video hoặc relink file LINK.",
    asset_changed: "Video nguồn đã thay đổi. Kiểm tra hoặc chọn lại file rồi thử lại.",
  };
  return code ? `${messages[code] ?? "Nhận diện chưa hoàn tất. Kiểm tra video rồi thử lại nếu được phép."} (${code})` : "Nhận diện chưa hoàn tất.";
}

function translationStatusLabel(status?: string) {
  const labels: Record<string, string> = { QUEUED: "Đang chờ", RUNNING: "Đang dịch", PARTIAL: "Một số câu đã xong", WAITING_FOR_QUOTA: "Nhà cung cấp đang giới hạn lượt gọi", REVIEW_REQUIRED: "Cần kiểm tra lại", FAILED: "Dịch thất bại", READY: "Đã dịch", STALE: "Kết quả thuộc phiên bản cũ", CANCELLED: "Đã hủy" };
  return status ? labels[status] ?? "Chưa bắt đầu" : "Chưa bắt đầu";
}

function translationPhaseLabel(phase?: string) {
  const labels: Record<string, string> = { starting_local_ai: "Đang khởi động AI Local", checking_input_budget: "Đang kiểm tra token và batch", translating: "Đang dịch" };
  return phase ? labels[phase] ?? "Đang xử lý bản dịch" : "Đang chuẩn bị bản dịch";
}

function translationFallbackLabel(reason?: string) {
  const labels: Record<string, string> = {
    expected_line_count_mismatch: "AI trả thiếu hoặc thừa câu",
    missing_or_malformed_label: "AI trả nhãn câu chưa hợp lệ",
    duplicate_label: "AI lặp nhãn câu",
    incorrect_label_order: "AI trả sai thứ tự câu",
    insufficient_output_token_budget: "không đủ token đầu ra",
    tokenized_input_exceeds_context: "đầu vào vượt giới hạn context",
    http_context_limit: "vượt giới hạn context",
    truncated_response: "AI chưa hoàn tất phản hồi",
    confirmed_inference_oom: "runtime báo thiếu VRAM khi suy luận",
  };
  return reason ? labels[reason] ?? "phản hồi chưa đạt yêu cầu" : "phản hồi chưa đạt yêu cầu";
}

function formatSeconds(microseconds: number) {
  return (microseconds / 1_000_000).toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

type AppRoute = { page: "home" } | { page: "workspace"; projectId: string; hub: number };
function readAppRoute(): AppRoute {
  const match = window.location.hash.match(/^#\/workspace\/([0-9a-f-]+)(?:\/(\d))?$/i);
  return match ? { page: "workspace", projectId: match[1], hub: Math.max(0, Math.min(3, Number(match[2] ?? 0))) } : { page: "home" };
}
function readExpandedActivityState(): Record<string, Record<string, boolean>> {
  try { return JSON.parse(sessionStorage.getItem("autodub:activity-expanded") ?? "{}"); }
  catch { return {}; }
}
type AppWorkspaceSession = { project_id: string; media_asset_id: string; selected_run_id?: string;
  transcript_tab?: "original" | "approved"; transcript_revision?: TranscriptRevision | null; transcript_editing?: boolean; transcript_dirty?: boolean;
  translation_tab?: "original" | "approved"; translation_show_draft?: boolean; translation_editing?: boolean;
  translation_edit_source?: "original" | "accepted"; translation_edits?: Record<string, string>;
  translation_run_id?: string; translation_source_revision_id?: string | null };
function readAppWorkspaceSession(projectId: string): AppWorkspaceSession | null {
  if (!projectId) return null;
  try {
    const state = JSON.parse(sessionStorage.getItem(`autodub:workspace-editor:${projectId}`) ?? "null") as AppWorkspaceSession | null;
    return state?.project_id === projectId ? state : null;
  } catch { return null; }
}
function clearAppWorkspaceSession(projectId: string, fields: (keyof AppWorkspaceSession)[]) {
  const state = readAppWorkspaceSession(projectId);
  if (!state) return;
  for (const field of fields) delete state[field];
  try { sessionStorage.setItem(`autodub:workspace-editor:${projectId}`, JSON.stringify(state)); } catch { /* Best effort; server drafts remain authoritative. */ }
}
function formatDate(value: string) { const date = new Date(value); return Number.isNaN(date.valueOf()) ? "—" : date.toLocaleString("vi-VN", { dateStyle: "medium", timeStyle: "short" }); }
function formatDuration(us?: number | null) { if (us == null || !Number.isFinite(us)) return "—"; const seconds = Math.round(us / 1_000_000); return `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds / 60) % 60).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`; }
function formatActivityClock(value: string | null) { if (!value) return "—"; const date = new Date(value); if (Number.isNaN(date.valueOf())) return "—"; const pad = (part: number) => String(part).padStart(2, "0"); return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())} · ${pad(date.getDate())}/${pad(date.getMonth() + 1)}/${date.getFullYear()}`; }
function formatElapsedMs(value: number) { if (!Number.isFinite(value) || value <= 0) return "—"; if (value < 1000) return "<1 giây"; const seconds = Math.floor(value / 1000); return `${String(Math.floor(seconds / 3600)).padStart(2, "0")}:${String(Math.floor(seconds / 60) % 60).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`; }
function jobSnapshot(job: ProjectJob): ImportJob { return { id: job.id, project_id: job.project_id, status: job.status,
  error_code: job.error_code, retry_available: job.retry_available, retry_block_reason: job.retry_block_reason,
  progress: job.progress as ImportJob["progress"] }; }

function sourceTranscriptDraft(run: ASRRun, projectId: string): TranscriptRevision {
  return {
    id: "", project_id: projectId, run_id: run.id, source_asset_id: run.source_asset_id,
    parent_revision_id: null, revision_no: 0, status: "DRAFT", lock_version: 0,
    created_at: run.created_at, accepted_at: null, is_active: false, is_current: false,
    active_generation: 0, run_status: run.status, duration_us: run.duration_us,
    segments: run.segments.map((segment) => ({
      row_id: segment.id, stable_segment_key: segment.id, position: segment.position,
      text: segment.source_text, start_us: segment.start_us, end_us: segment.end_us,
      parent_keys: [], coverage_group_id: null, coverage_status: "REVIEWED",
      source_segment_ids: [segment.id], source_texts: [segment.source_text], timing_warning: false,
    })),
  };
}

export function App() {
  const initialRoute = readAppRoute();
  const initialWorkspaceSession = useRef(initialRoute.page === "workspace" ? readAppWorkspaceSession(initialRoute.projectId) : null).current;
  const [connection, setConnection] = useState<Connection>({
    state: "checking",
    message: "Đang xác thực phiên và kết nối backend…",
    health: null,
  });
  const [retryCount, setRetryCount] = useState(0);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsLoaded, setProjectsLoaded] = useState(false);
  const [route, setRoute] = useState<AppRoute>(() => readAppRoute());
  const routeRef = useRef<AppRoute>(route);
  routeRef.current = route;
  const [homeQuery, setHomeQuery] = useState("");
  const [homeSort, setHomeSort] = useState<"recent" | "name">("recent");
  const [createOpen, setCreateOpen] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createMode, setCreateMode] = useState<"LINK" | "COPY">("LINK");
  const [preflight, setPreflight] = useState<VideoPreflight | null>(null);
  const [preflightBusy, setPreflightBusy] = useState(false);
  const [createError, setCreateError] = useState("");
  const [creatingVideoProject, setCreatingVideoProject] = useState(false);
  const [workspaceHub, setWorkspaceHub] = useState(() => { const initial = readAppRoute(); return initial.page === "workspace" ? initial.hub : 0; });
  const [projectJobs, setProjectJobs] = useState<ProjectJob[]>([]);
  const [projectJobsFresh, setProjectJobsFresh] = useState(false);
  const [projectJobsRefreshVersion, setProjectJobsRefreshVersion] = useState(0);
  const notifyProjectJobMutation = useCallback(() => setProjectJobsRefreshVersion((version) => version + 1), []);
  const [projectJobTotal, setProjectJobTotal] = useState(0);
  const [projectJobSummary, setProjectJobSummary] = useState<ProjectJobSummary | null>(null);
  const [loadingOlderJobs, setLoadingOlderJobs] = useState(false);
  const [videoPanelCollapsed, setVideoPanelCollapsed] = useState(false);
  const [expandedActivityStages, setExpandedActivityStages] = useState<Record<string, Record<string, boolean>>>(readExpandedActivityState);
  const [projectInfoOpen, setProjectInfoOpen] = useState(false);
  const [infoProject, setInfoProject] = useState<Project | null>(null);
  const initialImportJobRef = useRef<ImportJob | null>(null);
  const terminalImportJobHandled = useRef("");
  const terminalTranslationJobHandled = useRef("");
  const [projectError, setProjectError] = useState<string | null>(null);
  const [selectedProject, setSelectedProject] = useState(() => { const initial = readAppRoute(); return initial.page === "workspace" ? initial.projectId : ""; });
  const [importMode, setImportMode] = useState<"COPY" | "LINK">("LINK");
  const [sourceManagement, setSourceManagement] = useState(false);
  const [mediaAssets, setMediaAssets] = useState<MediaAsset[]>([]);
  const [importJob, setImportJob] = useState<ImportJob | null>(null);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [selectingMedia, setSelectingMedia] = useState(false);
  const [selectedMediaId, setSelectedMediaId] = useState(initialWorkspaceSession?.media_asset_id ?? "");
  const previousWorkspaceProject = useRef(selectedProject);
  const previousEditorContext = useRef(`${selectedProject}:${initialWorkspaceSession?.media_asset_id ?? ""}`);
  const [playingMediaId, setPlayingMediaId] = useState("");
  const [processingSource, setProcessingSource] = useState<ProcessingSource | null>(null);
  const [savingProcessingSource, setSavingProcessingSource] = useState(false);
  const [relinkingAssetId, setRelinkingAssetId] = useState("");
  const videoRef = useRef<HTMLVideoElement>(null);
  const workspaceContentRef = useRef<HTMLDivElement>(null);
  const hub1TableRef = useRef<HTMLDivElement>(null);
  const pendingSeek = useRef<{ assetId: string; timeSeconds: number } | null>(null);
  const [asrModelCached, setAsrModelCached] = useState(false);
  const [asrLanguage, setAsrLanguage] = useState("auto");
  const [asrJob, setAsrJob] = useState<ASRJob | null>(null);
  const [asrJobSourceId, setAsrJobSourceId] = useState("");
  const [selectedRun, setSelectedRun] = useState<ASRRun | null>(null);
  const [asrError, setAsrError] = useState<string | null>(null);
  const [asrResultState, setAsrResultState] = useState<"NOT_STARTED" | "LOADING" | "RETRYABLE_ERROR" | "RESOLVED_ACTIVE" | "RESOLVED_STALE" | "NO_VALID_RESULT">("NOT_STARTED");
  const [asrRetryNonce, setAsrRetryNonce] = useState(0);
  const asrInFlight = useRef(new Map<string, Promise<void>>());
  const [startingASR, setStartingASR] = useState(false);
  const [asrActionBusy, setAsrActionBusy] = useState(false);
  const [transcriptRevisions, setTranscriptRevisions] = useState<TranscriptRevision[]>([]);
  const [transcriptRevision, setTranscriptRevision] = useState<TranscriptRevision | null>(initialWorkspaceSession?.transcript_revision ?? null);
  const [transcriptDirty, setTranscriptDirty] = useState(initialWorkspaceSession?.transcript_dirty ?? false);
  const [transcriptEditing, setTranscriptEditing] = useState(initialWorkspaceSession?.transcript_editing ?? false);
  const transcriptEditContext = useRef({ dirty: transcriptDirty, editing: transcriptEditing });
  transcriptEditContext.current = { dirty: transcriptDirty, editing: transcriptEditing };
  const [transcriptSaving, setTranscriptSaving] = useState(false);
  const [transcriptError, setTranscriptError] = useState<string | null>(null);
  const [translationRun, setTranslationRun] = useState<TranslationRun | null>(null);
  const [translationJob, setTranslationJob] = useState<ImportJob | null>(null);
  const [localTranslationStatus, setLocalTranslationStatus] = useState<LocalTranslationStatus | null>(null);
  const [startingTranslation, setStartingTranslation] = useState(false);
  const [translationActionBusy, setTranslationActionBusy] = useState(false);
  const [translationEditor, setTranslationEditor] = useState<TranslationEditorState | null>(null);
  const [translationTab, setTranslationTab] = useState<"original" | "approved">(initialWorkspaceSession?.transcript_tab ?? "original");
  const [translationEditing, setTranslationEditing] = useState(initialWorkspaceSession?.translation_editing ?? false);
  const [translationEditSource, setTranslationEditSource] = useState<"original" | "accepted">(initialWorkspaceSession?.translation_edit_source ?? "original");
  const [translationShowDraft, setTranslationShowDraft] = useState(initialWorkspaceSession?.translation_show_draft ?? false);
  const [translationEdits, setTranslationEdits] = useState<Record<string, string>>(initialWorkspaceSession?.translation_edits ?? {});
  const [translationDirtyCount, setTranslationDirtyCount] = useState(Object.keys(initialWorkspaceSession?.translation_edits ?? {}).length);
  const [translationSaving, setTranslationSaving] = useState(false);
  const [translationReviewError, setTranslationReviewError] = useState<string | null>(null);
  const translationEditsRef = useRef<Record<string, string>>({});
  const translationBaselineRef = useRef<Record<string, string>>({});
  const translationDirtyRef = useRef(0);
  const [transcriptTab, setTranscriptTab] = useState<"original" | "approved">(initialWorkspaceSession?.transcript_tab ?? "original");
  const [audioHubTab, setAudioHubTab] = useState<"tts" | "sync">(() => {
    try { return sessionStorage.getItem(`autodub:audio-hub-tab:${selectedProject}`) === "sync" ? "sync" : "tts"; } catch { return "tts"; }
  });
  useEffect(() => { try { setAudioHubTab(sessionStorage.getItem(`autodub:audio-hub-tab:${selectedProject}`) === "sync" ? "sync" : "tts"); } catch { setAudioHubTab("tts"); } }, [selectedProject]);
  useEffect(() => { try { sessionStorage.setItem(`autodub:audio-hub-tab:${selectedProject}`, audioHubTab); } catch { /* retain the current tab for this session */ } }, [selectedProject, audioHubTab]);
  const translationEditorContext = useRef<{ projectId: string; mediaId: string; revisionId: string; runId: string } | null>(null);
  const selectedContext = useRef({ projectId: selectedProject, mediaId: selectedMediaId, revisionId: transcriptRevision?.id ?? null });
  selectedContext.current = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: transcriptRevision?.id ?? null };
  translationDirtyRef.current = translationDirtyCount;
  const savedTranscript = useRef<TranscriptRevision | null>(null);
  const cancelToOriginal = useRef(false);
  const [videoPlayheadUs, setVideoPlayheadUs] = useState(0);
  const activeTranscriptAccepted = transcriptRevisions.find((revision) => revision.run_id === selectedRun?.id && revision.status === "ACCEPTED" && revision.is_current) ?? null;
  const acceptedTranscriptContext = useRef<string | null>(activeTranscriptAccepted?.id ?? null);
  acceptedTranscriptContext.current = activeTranscriptAccepted?.id ?? null;
  const hasUnsavedEdits = transcriptDirty || translationDirtyCount > 0;
  const unsavedRef = useRef(false);
  unsavedRef.current = hasUnsavedEdits;

  useEffect(() => { try { sessionStorage.setItem("autodub:activity-expanded", JSON.stringify(expandedActivityStages)); } catch { /* keep in-memory view state */ } }, [expandedActivityStages]);

  const discardUnsavedEdits = () => {
    if (transcriptDirty || transcriptEditing) installTranscript(savedTranscript.current);
    translationEditsRef.current = {}; translationBaselineRef.current = {}; translationDirtyRef.current = 0;
    setTranslationEdits({}); setTranslationDirtyCount(0); setTranslationEditing(false);
    clearAppWorkspaceSession(selectedProject, ["transcript_revision", "transcript_editing", "transcript_dirty", "translation_edits", "translation_editing"]);
    setTranslationReviewError(null); setTranslationShowDraft(!!translationEditor?.draft);
    unsavedRef.current = false;
  };

  const confirmLeaveEdits = (action: string) => {
    if (!unsavedRef.current) return true;
    if (!window.confirm(`Bạn còn nội dung chưa lưu. ${action} sẽ bỏ phần đang nhập; bản nháp đã lưu và lịch sử vẫn được giữ. Tiếp tục?`)) return false;
    discardUnsavedEdits();
    return true;
  };

  const navigate = (target: AppRoute) => {
    const leavingWorkspace = target.page === "home" || target.page === "workspace" && target.projectId !== selectedProject;
    if (leavingWorkspace && !confirmLeaveEdits(target.page === "home" ? "Về Trang chủ" : "Chuyển Project")) return;
    const hash = target.page === "home" ? "#/home" : `#/workspace/${target.projectId}/${target.hub}`;
    window.location.hash = hash;
  };

  const installTranscript = useCallback((revision: TranscriptRevision | null) => {
    setTranscriptRevision(revision);
    savedTranscript.current = revision;
    cancelToOriginal.current = false;
    setTranscriptDirty(false);
    setTranscriptEditing(false);
    setTranscriptError(null);
  }, []);

  const loadCurrentASRResult = useCallback((projectId: string, sourceId: string, attempt = 0): Promise<void> => {
    const key = `${projectId}:${sourceId}`;
    const existing = asrInFlight.current.get(key);
    if (existing) return existing;
    const contextMatches = () => selectedContext.current.projectId === projectId && selectedContext.current.mediaId === sourceId;
    const request = (async () => {
      setAsrResultState("LOADING"); setAsrError(null);
      try {
        const runs = await fetchASRRuns(projectId);
        if (!contextMatches()) return;
        const matching = runs.filter((run) => run.project_id === projectId && run.source_asset_id === sourceId);
        const active = matching.filter((run) => run.is_active && run.is_current && ["READY", "NO_SPEECH", "REVIEW_REQUIRED"].includes(run.status) && run.artifact_status === "READY"
          && run.artifact_input_fingerprint === run.input_fingerprint && run.job_status === "READY"
          && run.attempt_status === "SUCCEEDED" && run.activation_outcome === "ACTIVE");
        if (active.length !== 1) {
          setSelectedRun(null);
          setAsrResultState(matching.some((run) => run.is_active || run.status === "READY") ? "RESOLVED_STALE" : "NO_VALID_RESULT");
          return;
        }
        const detail = await fetchASRRun(projectId, active[0].id);
        if (!contextMatches()) return;
        if (detail.source_asset_id !== sourceId || !detail.is_current || !detail.is_active
            || detail.producer_job_id !== active[0].producer_job_id || detail.producer_attempt_id !== active[0].producer_attempt_id
            || detail.activation_outcome !== "ACTIVE" || detail.artifact_status !== "READY" || detail.input_fingerprint !== detail.artifact_input_fingerprint) {
          setSelectedRun(null); setAsrResultState("RESOLVED_STALE"); return;
        }
        const revisions = await fetchTranscriptRevisions(projectId, sourceId);
        if (!contextMatches()) return;
        setSelectedRun(detail); setTranscriptRevisions(revisions); setAsrResultState("RESOLVED_ACTIVE");
        if (!transcriptEditContext.current.dirty && !transcriptEditContext.current.editing) {
          installTranscript(revisions.find((revision) => revision.run_id === detail.id && revision.status === "DRAFT")
            ?? revisions.find((revision) => revision.run_id === detail.id && revision.is_active) ?? null);
        }
      } catch (error) {
        if (!contextMatches()) return;
        if (attempt < 3) {
          await new Promise((resolve) => window.setTimeout(resolve, [500, 1000, 2000][attempt]));
          if (contextMatches()) { asrInFlight.current.delete(key); return loadCurrentASRResult(projectId, sourceId, attempt + 1); }
        }
        setAsrResultState("RETRYABLE_ERROR");
        setAsrError(error instanceof Error ? error.message : "Không tải được kết quả nhận diện.");
      }
    })().finally(() => { asrInFlight.current.delete(key); });
    asrInFlight.current.set(key, request);
    return request;
  }, [installTranscript]);

  const check = useCallback(async (signal?: AbortSignal) => {
    try {
      await establishSession();
      const health = await fetchBackendHealth(signal);
      setConnection({ state: "online", message: "Backend đang phản hồi", health });
      try {
        setProjects(await fetchProjects(signal));
        setProjectsLoaded(true);
        setProjectError(null);
      } catch (error) {
        if (signal?.aborted) return;
        setProjectsLoaded(true);
        setProjectError(error instanceof Error ? error.message : "Không tải được Project.");
      }
    } catch (error) {
      if (signal?.aborted) return;
      setConnection({
        state: "offline",
        message: error instanceof Error ? error.message : "Không kết nối được backend.",
        health: null,
      });
    }
  }, []);

  useEffect(() => {
    const onHashChange = () => {
      const next = readAppRoute();
      const previous = routeRef.current;
      if (next.page === "workspace" && previous.page === "workspace" && next.projectId === previous.projectId && next.hub !== previous.hub) {
        if (workspaceContentRef.current) sessionStorage.setItem(`autodub:hub-scroll:${previous.projectId}:${previous.hub}`, String(workspaceContentRef.current.scrollTop));
      }
      if (unsavedRef.current && (next.page !== previous.page || next.page === "workspace" && previous.page === "workspace" && next.projectId !== previous.projectId)) {
        if (!window.confirm("Bạn còn nội dung chưa lưu. Điều hướng sẽ bỏ phần đang nhập; bản nháp đã lưu vẫn được giữ. Tiếp tục?")) {
          const oldHash = previous.page === "home" ? "#/home" : `#/workspace/${previous.projectId}/${previous.hub}`;
          window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${oldHash}`);
          return;
        }
        discardUnsavedEdits();
      }
      setRoute(next);
      if (next.page === "workspace") {
        setSelectedProject(next.projectId);
        setWorkspaceHub(next.hub);
        sessionStorage.setItem(`autodub:last-hub:${next.projectId}`, String(next.hub));
      } else if (videoRef.current) videoRef.current.pause();
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (route.page !== "workspace" || !selectedProject) return;
    const stored = Number(sessionStorage.getItem(`autodub:hub-scroll:${selectedProject}:${workspaceHub}`) ?? "0");
    requestAnimationFrame(() => { if (workspaceContentRef.current) workspaceContentRef.current.scrollTop = Number.isFinite(stored) ? stored : 0; });
  }, [route.page, selectedProject, workspaceHub]);

  useEffect(() => { if (workspaceHub === 3 || route.page !== "workspace") videoRef.current?.pause(); }, [workspaceHub, route.page]);

  useEffect(() => {
    if (!projectsLoaded || route.page !== "workspace" || connection.state !== "online") return;
    if (!projects.some((item) => item.id === route.projectId)) {
      setProjectError("Project không còn khả dụng. Danh sách đã được cập nhật.");
      window.location.hash = "#/home";
    }
  }, [connection.state, projects, projectsLoaded, route]);

  const openCreateProject = () => {
    setCreateName(""); setCreateMode("LINK"); setPreflight(null); setCreateError(""); setCreateOpen(true);
  };

  const selectProjectVideo = async () => {
    setPreflightBusy(true); setCreateError("");
    try {
      const selected = await preflightProjectVideo();
      setPreflight(selected);
      setCreateName((current) => current.trim() ? current : selected.display_name.replace(/\.[^.]+$/, ""));
    } catch (error) {
      const message = error instanceof Error ? error.message : "Không thể chọn video.";
      if (!message.toLowerCase().includes("cancel") && !message.toLowerCase().includes("hủy")) setCreateError(message);
    } finally { setPreflightBusy(false); }
  };

  const createProjectKey = useRef({ payload: "", key: "" });
  const createWithVideo = async () => {
    if (!preflight || !createName.trim() || creatingVideoProject) return;
    const payload = JSON.stringify([createName.trim(), preflight.selection_id, createMode]);
    if (createProjectKey.current.payload !== payload) createProjectKey.current = { payload, key: crypto.randomUUID() };
    setCreatingVideoProject(true); setCreateError("");
    try {
      const result = await createProjectWithVideo(createName.trim(), preflight.selection_id, createMode, createProjectKey.current.key);
      const next = await fetchProjects(); setProjects(next); setProjectsLoaded(true);
      createProjectKey.current = { payload: "", key: "" };
      setCreateOpen(false); setPreflight(null);
      initialImportJobRef.current = result.job; setSelectedProject(result.project_id);
      window.location.hash = `#/workspace/${result.project_id}/0`;
    } catch (error) {
      setCreateError(error instanceof Error ? error.message : "Không thể tạo Project và bắt đầu nhập video.");
    } finally { setCreatingVideoProject(false); }
  };

  const openProject = (project: Project) => {
    const last = Number(sessionStorage.getItem(`autodub:last-hub:${project.id}`) ?? "0");
    navigate({ page: "workspace", projectId: project.id, hub: Number.isInteger(last) && last >= 0 && last <= 3 ? last : 0 });
  };

  const switchHub = (hub: number) => {
    if (!selectedProject || hub < 0 || hub > 3) return;
    if (workspaceContentRef.current) sessionStorage.setItem(`autodub:hub-scroll:${selectedProject}:${workspaceHub}`, String(workspaceContentRef.current.scrollTop));
    navigate({ page: "workspace", projectId: selectedProject, hub });
  };

  const homeProjects = [...projects]
    .filter((item) => `${item.name} ${item.source_display_name ?? ""}`.toLocaleLowerCase("vi").includes(homeQuery.toLocaleLowerCase("vi")))
    .sort((a, b) => homeSort === "name" ? a.name.localeCompare(b.name, "vi") : b.updated_at.localeCompare(a.updated_at));

  const selectedProjectJobs = projectJobs.filter((job) => job.project_id === selectedProject);
  const activeProjectJob = selectedProjectJobs.find((job) => ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status)) ?? null;
  const stageNames: Record<string, string> = { media_import: "Nhập video", asr_transcription: "Nhận diện lời thoại", local_translation: "Dịch thuật", gemini_translation: "Dịch thuật · lịch sử", cloudflare_translation: "Dịch thuật · lịch sử", vieneu_batch: "Tạo giọng đọc", vieneu_preview: "Nghe thử giọng đọc", adaptive_sync: "Đồng bộ audio/video", subtitle_prepare: "Nhận diện phụ đề", video_render: "Xuất video", render_preview: "Xem trước video", edge_tts_batch: "TTS MP3 · lịch sử", edge_tts_preview: "Nghe thử TTS · lịch sử" };
  const activityStages = Object.values(selectedProjectJobs.reduce<Record<string, ProjectJob[]>>((groups, job) => {
    (groups[job.kind] ??= []).push(job); return groups;
  }, {})).map((jobs) => {
    const attempts = jobs.flatMap((job) => (job.attempts ?? []).map((attempt) => ({ ...attempt, job })));
    const active = jobs.some((job) => ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status));
    const latest = [...jobs].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
    const starts = attempts.map((attempt) => attempt.started_at ? Date.parse(attempt.started_at) : NaN).filter(Number.isFinite);
    const ends = attempts.map((attempt) => attempt.ended_at ? Date.parse(attempt.ended_at) : NaN).filter(Number.isFinite);
    const startedAt = starts.length ? new Date(Math.min(...starts)).toISOString() : null;
    const endedAt = !active && ends.length ? new Date(Math.max(...ends)).toISOString() : null;
    const spans = attempts.filter((attempt) => attempt.started_at).map((attempt) => [Date.parse(attempt.started_at!), attempt.ended_at ? Date.parse(attempt.ended_at) : Date.now()] as const).filter(([start, end]) => end > start).sort((a, b) => a[0] - b[0]);
    let elapsedMs = 0, spanStart = 0, spanEnd = 0;
    for (const [start, end] of spans) { if (spanEnd && start <= spanEnd) spanEnd = Math.max(spanEnd, end); else { elapsedMs += spanEnd - spanStart; spanStart = start; spanEnd = end; } }
    elapsedMs += spanEnd - spanStart;
    const status = active ? "RUNNING" : latest.status;
    return { kind: latest.kind, name: stageNames[latest.kind] ?? latest.kind, jobs, attempts, latest, active, status, startedAt, endedAt, elapsedMs };
  }).sort((a, b) => (a.startedAt ?? a.jobs[0].created_at).localeCompare(b.startedAt ?? b.jobs[0].created_at));

  useEffect(() => {
    if (!selectedProject || connection.state !== "online") return;
    let stopped = false; let timer: number | undefined;
    const poll = async () => {
      try {
        const page = await fetchProjectJobs(selectedProject, 100, 0);
        if (stopped || selectedContext.current.projectId !== selectedProject) return;
        setProjectJobsFresh(true);
        setProjectJobTotal(page.total);
        setProjectJobSummary(page.summary);
        setProjectJobs((current) => {
          const refreshed = new Map(current.map((job) => [job.id, job]));
          for (const job of page.items) refreshed.set(job.id, job);
          return [...refreshed.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
        });
        const active = page.items.some((job) => ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status));
        timer = window.setTimeout(poll, active ? 1000 : 8000);
      } catch { if (!stopped) { setProjectJobsFresh(false); timer = window.setTimeout(poll, 5000); } }
    };
    void poll();
    return () => { stopped = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [selectedProject, connection.state, projectJobsRefreshVersion]);

  useEffect(() => {
    setProjectJobs([]); setProjectJobTotal(0); setProjectJobSummary(null); setProjectJobsFresh(false);
  }, [selectedProject]);

  const loadOlderJobs = async () => {
    if (!selectedProject || loadingOlderJobs || projectJobs.length >= projectJobTotal) return;
    setLoadingOlderJobs(true);
    try {
      const page = await fetchProjectJobs(selectedProject, 100, projectJobs.length);
      setProjectJobTotal(page.total);
      setProjectJobSummary(page.summary);
      setProjectJobs((current) => {
        const existing = new Set(current.map((job) => job.id));
        return [...current, ...page.items.filter((job) => !existing.has(job.id))];
      });
    } catch (error) { setProjectError(error instanceof Error ? error.message : "Không tải được lịch sử tác vụ cũ hơn."); }
    finally { setLoadingOlderJobs(false); }
  };

  const modalOpen = createOpen || projectInfoOpen;
  const creatingVideoProjectRef = useRef(creatingVideoProject);
  creatingVideoProjectRef.current = creatingVideoProject;
  useEffect(() => {
    if (!modalOpen) return;
    const previousFocus = document.activeElement as HTMLElement | null;
    const dialog = document.querySelector<HTMLElement>("[role=dialog][aria-modal=true]");
    const focusable = dialog ? [...dialog.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex="0"]')] : [];
    focusable[0]?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (createOpen && !creatingVideoProjectRef.current) { setCreateOpen(false); setPreflight(null); }
        else if (projectInfoOpen) setProjectInfoOpen(false);
      }
      if (event.key === "Tab" && focusable.length) {
        const first = focusable[0], last = focusable.at(-1)!;
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); if (previousFocus?.isConnected) previousFocus.focus(); };
  }, [modalOpen]);

  const retireMedia = async (asset:MediaAsset) => {
    if ((transcriptDirty || translationDirtyCount>0) && !window.confirm("Bạn còn thay đổi chưa lưu. Xóa video sẽ bỏ các thay đổi đang nhập. Tiếp tục?")) return;
    if (!window.confirm(`Xóa “${asset.display_name}” khỏi Project? Video sẽ biến mất khỏi ứng dụng; file trên máy vẫn được giữ nguyên.`)) return;
    try {
      await deleteMedia(selectedProject,asset);
      if(videoRef.current){videoRef.current.pause();videoRef.current.removeAttribute("src");videoRef.current.load();}
      setPlayingMediaId("");setMediaAssets((items)=>items.filter((item)=>item.id!==asset.id));
      if(selectedMediaId===asset.id){setSelectedMediaId("");setProcessingSource(null);setSelectedRun(null);setTranscriptRevision(null);setTranscriptRevisions([]);setTranslationRun(null);setTranslationEditor(null);setTranslationJob(null);}
      await refreshMedia(selectedProject); await refreshProcessingSource(selectedProject);
    } catch(error){setMediaError(error instanceof Error?error.message:"Không xóa được video.");}
  };

  const retireProject = async(project:Project)=>{
    if((transcriptDirty||translationDirtyCount>0)&&!window.confirm("Bạn còn thay đổi chưa lưu. Xóa Project sẽ bỏ trạng thái đang nhập. Tiếp tục?"))return;
    if(!window.confirm(`Xóa Project “${project.name}”? Project và video sẽ biến mất khỏi ứng dụng; các file trên máy vẫn được giữ nguyên.`))return;
    try{
      await deleteProjectApi(project); const next=await fetchProjects(); setProjects(next);
      if(selectedProject===project.id){setSelectedProject("");setMediaAssets([]);setImportJob(null);setSelectedMediaId("");setPlayingMediaId("");setProcessingSource(null);setSelectedRun(null);setAsrJob(null);setTranscriptRevision(null);setTranscriptRevisions([]);setTranslationRun(null);setTranslationEditor(null);setTranslationJob(null);if(videoRef.current){videoRef.current.pause();videoRef.current.removeAttribute("src");videoRef.current.load();} window.location.hash="#/home";}
      setProjectInfoOpen(false);
    }catch(error){setProjectError(error instanceof Error?error.message:"Không xóa được Project.");}
  };

  const refreshMedia = useCallback(async (projectId: string) => {
    if (!projectId) { setMediaAssets([]); return; }
    try { setMediaAssets(await fetchMedia(projectId)); setMediaError(null); }
    catch (error) { setMediaError(error instanceof Error ? error.message : "Không tải được media."); }
  }, []);

  const refreshProcessingSource = useCallback(async (projectId: string) => {
    if (!projectId) { setProcessingSource(null); setSelectedMediaId(""); return; }
    try {
      const source = await fetchProcessingSource(projectId);
      setProcessingSource(source);
      setSelectedMediaId(source.media_asset_id ?? "");
      setPlayingMediaId(source.media_asset_id ?? "");
    } catch (error) { setMediaError(error instanceof Error ? error.message : "Không tải được video xử lý."); }
  }, []);

  useEffect(() => { void refreshMedia(selectedProject); }, [selectedProject, refreshMedia]);

  useEffect(() => {
    if (previousWorkspaceProject.current === selectedProject) return;
    previousWorkspaceProject.current = selectedProject;
    const saved = readAppWorkspaceSession(selectedProject);
    setMediaAssets([]); setImportJob(initialImportJobRef.current?.project_id === selectedProject ? initialImportJobRef.current : null); initialImportJobRef.current = null; setMediaError(null); setProcessingSource(null);
    setSelectedRun(null); setAsrJob(null); setAsrError(null);
    setTranscriptRevisions([]); installTranscript(saved?.transcript_revision ?? null);
    setTranslationRun(null); setTranslationJob(null); setTranslationEditor(null); translationEditorContext.current = null;
    translationEditsRef.current = saved?.translation_edits ?? {}; translationBaselineRef.current = {}; translationDirtyRef.current = Object.keys(saved?.translation_edits ?? {}).length;
    setTranslationEdits(saved?.translation_edits ?? {}); setTranslationDirtyCount(Object.keys(saved?.translation_edits ?? {}).length); setTranslationEditing(saved?.translation_editing ?? false); setTranslationShowDraft(saved?.translation_show_draft ?? false);
    setSelectedMediaId(saved?.media_asset_id ?? ""); setTranscriptTab(saved?.transcript_tab ?? "original");
    setTranslationTab(saved?.transcript_tab ?? "original"); setTranslationEditSource(saved?.translation_edit_source ?? "original");
    setTranscriptDirty(saved?.transcript_dirty ?? false); setTranscriptEditing(saved?.transcript_editing ?? false);
    setTranslationReviewError(null);
    setPlayingMediaId(""); setVideoPlayheadUs(0); pendingSeek.current = null;
    if (videoRef.current) { videoRef.current.pause(); videoRef.current.removeAttribute("src"); videoRef.current.load(); }
  }, [selectedProject]);

  useEffect(() => {
    if (!selectedProject || !selectedMediaId) return;
    const context = `${selectedProject}:${selectedMediaId}`;
    if (previousEditorContext.current === context) return;
    previousEditorContext.current = context;
    const saved = readAppWorkspaceSession(selectedProject);
    const matching = saved?.media_asset_id === selectedMediaId ? saved : null;
    translationEditsRef.current = matching?.translation_edits ?? {}; translationBaselineRef.current = {}; translationDirtyRef.current = Object.keys(matching?.translation_edits ?? {}).length;
    setTranslationEdits(matching?.translation_edits ?? {}); setTranslationDirtyCount(Object.keys(matching?.translation_edits ?? {}).length); setTranslationEditing(matching?.translation_editing ?? false); setTranslationShowDraft(matching?.translation_show_draft ?? false);
    setTranscriptRevision(matching?.transcript_revision ?? null); setTranscriptDirty(matching?.transcript_dirty ?? false); setTranscriptEditing(matching?.transcript_editing ?? false);
    setTranscriptTab(matching?.transcript_tab ?? "original"); setTranslationTab(matching?.transcript_tab ?? "original"); setTranslationEditSource(matching?.translation_edit_source ?? "original");
    setTranslationReviewError(null); setTranscriptError(null);
  }, [selectedProject, selectedMediaId]);

  useEffect(() => {
    if (!selectedProject || !selectedMediaId || !hub1TableRef.current) return;
    const saved = Number(sessionStorage.getItem(`autodub:hub1-table-scroll:${selectedProject}:${selectedMediaId}`) ?? "0");
    if (Number.isFinite(saved) && saved >= 0) hub1TableRef.current.scrollTop = saved;
  }, [selectedProject, selectedMediaId, selectedRun?.id]);

  useEffect(() => {
    if (!selectedProject || !selectedMediaId || !selectedRun || selectedRun.project_id !== selectedProject || selectedRun.source_asset_id !== selectedMediaId) return;
    const previous = readAppWorkspaceSession(selectedProject);
    const snapshot: AppWorkspaceSession = {
      project_id: selectedProject, media_asset_id: selectedMediaId,
      selected_run_id: selectedRun.id,
      transcript_tab: transcriptTab, transcript_revision: transcriptRevision,
      transcript_editing: transcriptEditing, transcript_dirty: transcriptDirty,
      translation_tab: translationTab, translation_show_draft: translationShowDraft,
      translation_editing: translationEditing, translation_edit_source: translationEditSource,
      translation_edits: translationDirtyCount ? translationEdits : (previous?.translation_edits ?? {}),
      translation_run_id: translationRun?.id ?? previous?.translation_run_id,
      translation_source_revision_id: activeTranscriptAccepted?.id ?? previous?.translation_source_revision_id,
    };
    try { sessionStorage.setItem(`autodub:workspace-editor:${selectedProject}`, JSON.stringify(snapshot)); } catch { /* Keep the live workspace usable if session storage is full. */ }
  }, [selectedProject, selectedMediaId, selectedRun?.id, transcriptTab, transcriptRevision, transcriptEditing,
      transcriptDirty, translationTab, translationShowDraft, translationEditing, translationEditSource,
      translationEdits, translationDirtyCount, translationRun?.id, activeTranscriptAccepted?.id]);

  useEffect(() => {
    if (connection.state !== "online") return;
    void fetchASRModels().then((result) => setAsrModelCached(result.items.find((item) => item.id === "base")?.cached ?? false)).catch(() => setAsrModelCached(false));
  }, [connection.state]);

  useEffect(() => {
    if (connection.state !== "online") { setLocalTranslationStatus(null); return; }
    let stopped = false;
    void fetchLocalTranslationStatus().then((status) => { if (!stopped) setLocalTranslationStatus(status); })
      .catch(() => { if (!stopped) setLocalTranslationStatus({ configured: false, model_id: "Hy-MT3-7B-Q4_K_M", error_code: "local_translation_status_unavailable" }); });
    return () => { stopped = true; };
  }, [connection.state]);

  useEffect(() => {
    setSelectedRun(null); setAsrJob(null);
    if (!selectedProject) return;
    void refreshProcessingSource(selectedProject);
  }, [selectedProject, refreshProcessingSource]);

  useEffect(() => {
    setSelectedRun(null); setTranscriptRevisions([]); setAsrError(null);
    if (!selectedProject || !selectedMediaId) { setAsrResultState("NOT_STARTED"); return; }
    void loadCurrentASRResult(selectedProject, selectedMediaId);
  }, [selectedProject, selectedMediaId, loadCurrentASRResult]);
  useEffect(() => {
    if (asrRetryNonce > 0 && selectedProject && selectedMediaId) void loadCurrentASRResult(selectedProject, selectedMediaId);
  }, [asrRetryNonce, selectedProject, selectedMediaId, loadCurrentASRResult]);

  useEffect(() => {
    let stopped = false;
    setTranslationRun(null);
    if (!selectedProject || !selectedMediaId) return;
    const context = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: transcriptRevisions.find((revision) => revision.run_id === selectedRun?.id && revision.status === "ACCEPTED" && revision.is_current)?.id ?? null };
    if (!context.revisionId) { setTranslationJob(null); setTranslationRun(null); return; }
    const stillCurrent = () => !stopped && selectedContext.current.projectId === context.projectId
      && selectedContext.current.mediaId === context.mediaId && acceptedTranscriptContext.current === context.revisionId;
    void (async () => {
      const runs = await fetchTranslationRuns(context.projectId);
      if (!stillCurrent()) return;
      const current = runs.find((run) => run.project_id === context.projectId && run.source_asset_id === context.mediaId && run.transcript_revision_id === context.revisionId);
      if (!current) { setTranslationRun(null); setTranslationJob(null); return; }
      setTranslationRun(current);
    })().catch((error) => { if (stillCurrent()) setTranslationReviewError(error instanceof Error ? error.message : "Không tải được bản dịch đã lưu."); });
    return () => { stopped = true; };
  }, [selectedProject, selectedMediaId, selectedRun?.id, transcriptRevisions]);

  useEffect(() => {
    const run = translationRun;
    if (!run || run.provider !== "local") { setTranslationJob(null); return; }
    const tracked = selectedProjectJobs.find((job) => job.id === run.producer_job_id);
    if (!tracked) return;
    const next = jobSnapshot(tracked);
    setTranslationJob((current) => current?.status === next.status && current.progress?.phase === next.progress?.phase
      && current.progress?.completed_units === next.progress?.completed_units && current.progress?.batch_limit === next.progress?.batch_limit
      ? current : next);
    if (["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(next.status)) return;
    const terminalKey = `${next.id}:${next.status}`;
    if (terminalTranslationJobHandled.current === terminalKey) return;
    terminalTranslationJobHandled.current = terminalKey;
    let stopped = false;
    const stillCurrent = () => !stopped && selectedContext.current.projectId === run.project_id
      && selectedContext.current.mediaId === run.source_asset_id && acceptedTranscriptContext.current === run.transcript_revision_id;
    void fetchTranslationRun(run.project_id, run.id).then((latest) => { if (stillCurrent()) setTranslationRun(latest); })
      .catch(() => { /* Job status remains available if richer Run details are temporarily unavailable. */ });
    return () => { stopped = true; };
  }, [selectedProjectJobs, translationRun?.id, translationRun?.provider, translationRun?.producer_job_id, translationRun?.project_id, translationRun?.source_asset_id, translationRun?.transcript_revision_id]);

  useEffect(() => {
    let stopped = false;
    const run = translationRun;
    if (!run || run.status !== "READY") {
      setTranslationEditor(null);
      translationEditorContext.current = null;
      return;
    }
    const context = { projectId: run.project_id, mediaId: run.source_asset_id, revisionId: run.transcript_revision_id, runId: run.id };
    translationEditorContext.current = context;
    void fetchTranslationEditor(context.projectId, context.runId).then((editor) => {
      const selected = selectedContext.current;
      const saved = readAppWorkspaceSession(context.projectId);
      const restoreEdits = saved?.media_asset_id === context.mediaId && saved.translation_run_id === context.runId
        && saved.translation_source_revision_id === context.revisionId && saved.translation_editing && !!saved.translation_edits;
      if (stopped || translationDirtyRef.current > 0 && !restoreEdits || selected.projectId !== context.projectId || selected.mediaId !== context.mediaId
          || acceptedTranscriptContext.current !== context.revisionId || editor.project_id !== context.projectId || editor.run_id !== context.runId
          || editor.source_asset_id !== context.mediaId || editor.transcript_revision_id !== context.revisionId) return;
      setTranslationEditor(editor);
      if (restoreEdits) {
        const baselineUnits = editor.draft?.units ?? [];
        const baseline = Object.fromEntries(baselineUnits.map((unit) => [unit.unit_id, unit.final_text]));
        const edits = Object.fromEntries(Object.entries(saved.translation_edits ?? {}).filter(([unitId, text]) => unitId in baseline && text !== baseline[unitId]));
        translationBaselineRef.current = baseline; translationEditsRef.current = edits; translationDirtyRef.current = Object.keys(edits).length;
        setTranslationEdits(edits); setTranslationDirtyCount(Object.keys(edits).length); setTranslationEditing(Object.keys(edits).length > 0);
        setTranslationEditSource(saved.translation_edit_source ?? (editor.draft?.source_kind === "ACCEPTED_REVISION" ? "accepted" : "original"));
        setTranslationShowDraft(saved.translation_show_draft ?? !!editor.draft);
      } else {
        setTranslationShowDraft(!!editor.draft);
        if (editor.draft) setTranslationEditSource(editor.draft.source_kind === "ACCEPTED_REVISION" ? "accepted" : "original");
      }
    }).catch((error) => {
      const selected = selectedContext.current;
      if (!stopped && selected.projectId === context.projectId && selected.mediaId === context.mediaId && acceptedTranscriptContext.current === context.revisionId)
        setTranslationReviewError(error instanceof Error ? error.message : "Không tải được trạng thái bản dịch đã lưu.");
    });
    return () => { stopped = true; };
  }, [translationRun?.id, translationRun?.status]);

  const originalTranslationUnits: TranslationRevisionUnit[] = translationEditor?.original_units ?? (translationRun?.units ?? []).filter((unit) => !!(unit.final_text ?? unit.pass2_text)).map((unit) => ({
    unit_id: unit.unit_id, logical_unit_key: unit.logical_unit_key, position: unit.position,
    revision_segment_ids: unit.revision_segment_ids, source_segment_ids: unit.source_segment_ids,
    source_text: unit.source_text, start_us: unit.start_us, end_us: unit.end_us,
    final_text: unit.final_text ?? unit.pass2_text ?? "", unit_fingerprint: "", text_origin: "PROVIDER_OUTPUT",
  }));
  const showingAcceptedTranslation = translationTab === "approved";
  const showingDraftTranslation = !showingAcceptedTranslation && translationShowDraft && !!translationEditor?.draft;
  const visibleTranslationUnits = showingAcceptedTranslation ? translationEditor?.accepted?.units ?? []
    : showingDraftTranslation ? translationEditor?.draft?.units ?? [] : originalTranslationUnits;
  const visibleTranslationEditable = translationEditing && showingDraftTranslation && !translationSaving;
  const approvedViewRevision = transcriptEditing || transcriptRevision?.status === "DRAFT" ? transcriptRevision : activeTranscriptAccepted ?? transcriptRevision;
  const contentTranscriptSegments = transcriptTab === "original"
    ? selectedRun?.project_id === selectedProject && selectedRun.source_asset_id === selectedMediaId ? selectedRun.segments.map((segment) => ({ key: segment.id, sourceId: segment.id, startUs: segment.start_us, endUs: segment.end_us, text: segment.source_text, editable: false })) : []
    : approvedViewRevision?.segments.map((segment) => ({ key: segment.row_id, sourceId: segment.row_id, startUs: segment.start_us, endUs: segment.end_us, text: segment.text, editable: transcriptEditing })) ?? [];
  const contentUsesTranslation = transcriptTab === "approved" && !!approvedViewRevision?.id && translationRun?.status === "READY"
    && translationRun.transcript_revision_id === approvedViewRevision.id && translationEditor?.run_id === translationRun.id
    && translationEditor.transcript_revision_id === approvedViewRevision.id;
  const hasApprovedLineage = !!activeTranscriptAccepted?.id && translationRun?.status === "READY"
    && translationRun.transcript_revision_id === activeTranscriptAccepted.id
    && translationEditor?.transcript_revision_id === activeTranscriptAccepted.id && !!translationEditor.accepted;
  const originalTranslationBySegmentId = new Map((translationRun?.status === "READY" && translationRun.transcript_revision_id === activeTranscriptAccepted?.id && activeTranscriptAccepted?.run_id === selectedRun?.id ? visibleTranslationUnits : [])
    .filter((unit) => unit.source_segment_ids.length === 1 && selectedRun?.segments.some((segment) => segment.id === unit.source_segment_ids[0] && segment.source_text === unit.source_text))
    .map((unit) => [unit.source_segment_ids[0], unit]));
  useEffect(() => {
    let stopped = false;
    setTranscriptRevisions([]);
    installTranscript(null);
    if (!selectedProject || !selectedMediaId) return;
    void fetchTranscriptRevisions(selectedProject, selectedMediaId).then((revisions) => {
      if (stopped) return;
      setTranscriptRevisions(revisions);
      const saved = readAppWorkspaceSession(selectedProject);
      const cached = saved?.media_asset_id === selectedMediaId && saved.transcript_revision?.run_id === selectedRun?.id
        ? saved.transcript_revision : null;
      const cachedServerRevision = cached?.id ? revisions.find((revision) => revision.id === cached.id && revision.lock_version === cached.lock_version) : null;
      const cachedIsSafe = !!cached && (cached.id === "" || !!cachedServerRevision);
      const preferred = revisions.find((revision) => revision.status === "DRAFT") ?? revisions.find((revision) => revision.is_active) ?? null;
      if (cachedIsSafe) {
        const baseline = cached!.id ? cachedServerRevision ?? preferred : preferred;
        savedTranscript.current = baseline;
        setTranscriptRevision(cached!);
        setTranscriptDirty(saved?.transcript_dirty ?? false);
        setTranscriptEditing(saved?.transcript_editing ?? false);
        setTranscriptError(null);
      } else installTranscript(preferred);
    }).catch((error) => { if (!stopped) setTranscriptError(error instanceof Error ? error.message : "Không tải được lời thoại đã lưu."); });
    return () => { stopped = true; };
  }, [selectedProject, selectedMediaId, selectedRun?.id, installTranscript]);

  useEffect(() => {
    let stopped = false;
    if (!selectedProject || !selectedRun || selectedRun.source_asset_id !== selectedMediaId) return;
    void fetchTranscriptRevisions(selectedProject, selectedMediaId).then((revisions) => {
      if (stopped) return;
      setTranscriptRevisions(revisions);
      if (!transcriptDirty && !transcriptEditing) {
        const matching = revisions.filter((revision) => revision.run_id === selectedRun.id);
        installTranscript(matching.find((revision) => revision.status === "DRAFT") ?? matching.find((revision) => revision.is_active) ?? null);
      }
    }).catch((error) => { if (!stopped) setTranscriptError(error instanceof Error ? error.message : "Không tải được phiên bản lời thoại."); });
    return () => { stopped = true; };
  }, [selectedProject, selectedMediaId, selectedRun?.id, transcriptDirty, transcriptEditing, installTranscript]);

  useEffect(() => {
    if (!importJob || importJob.project_id !== selectedProject) return;
    const tracked = selectedProjectJobs.find((job) => job.id === importJob.id);
    if (!tracked) return;
    const next = jobSnapshot(tracked);
    setImportJob((current) => current?.status === next.status && current.progress?.fraction === next.progress?.fraction
      && current.progress?.phase === next.progress?.phase ? current : next);
    if (["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(next.status)) return;
    const terminalKey = `${next.id}:${next.status}`;
    if (terminalImportJobHandled.current === terminalKey) return;
    terminalImportJobHandled.current = terminalKey;
    if (next.status === "READY") { void refreshMedia(next.project_id); void refreshProcessingSource(next.project_id); }
    else if (["FAILED", "CANCELLED", "INTERRUPTED"].includes(next.status)) setMediaError(next.error_code ? `Import dừng: ${next.error_code.replaceAll("_", " ")}.` : "Import thất bại.");
  }, [selectedProject, selectedProjectJobs, importJob?.id, importJob?.project_id, refreshMedia, refreshProcessingSource]);

  const trackedASRJob = selectedProjectJobs.find((job) => job.id === asrJob?.id && job.project_id === selectedProject) ?? null;
  useEffect(() => {
    if (!asrJob || asrJob.project_id !== selectedProject || !trackedASRJob || trackedASRJob.id !== asrJob.id
        || asrJobSourceId !== selectedMediaId) return;
    const next = jobSnapshot(trackedASRJob) as ASRJob;
    setAsrJob((current) => current?.id === next.id && current.status === next.status && current.progress?.phase === next.progress?.phase ? current : next);
    if (["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(next.status)) return;
    if (next.status === "READY") {
      void loadCurrentASRResult(next.project_id, asrJobSourceId);
      void fetchASRModels().then((result) => setAsrModelCached(result.items.find((item) => item.id === "base")?.cached ?? false)).catch(() => undefined);
    } else if (["FAILED", "CANCELLED", "INTERRUPTED"].includes(next.status)) {
      setAsrError(asrFailureLabel(next.error_code));
      void fetchASRModels().then((result) => setAsrModelCached(result.items.find((item) => item.id === "base")?.cached ?? false)).catch(() => setAsrModelCached(false));
    }
  }, [selectedProject, selectedMediaId, asrJob?.id, asrJob?.project_id, asrJobSourceId,
    trackedASRJob?.id, trackedASRJob?.status, trackedASRJob?.error_code, trackedASRJob?.attempt?.id,
    trackedASRJob?.attempt?.attempt_no, trackedASRJob?.progress?.phase, loadCurrentASRResult]);

  const startImport = async () => {
    if (!selectedProject) return;
    setSelectingMedia(true); setMediaError(null); setImportJob(null);
    try {
      const selection = await chooseSource(selectedProject);
      const job = await importSelected(selectedProject, selection.selection_id, importMode);
      setImportJob(job);
      notifyProjectJobMutation();
      setSourceManagement(false); setProjectInfoOpen(false);
    } catch (error) { notifyProjectJobMutation(); setMediaError(error instanceof Error ? error.message : "Không thể import video."); }
    finally { setSelectingMedia(false); }
  };

  const startRelink = async (asset: MediaAsset) => {
    if (!selectedProject) return;
    setRelinkingAssetId(asset.id); setMediaError(null);
    try {
      await relinkMedia(selectedProject, asset);
      await refreshMedia(selectedProject);
      await refreshProcessingSource(selectedProject);
    } catch (error) { setMediaError(error instanceof Error ? error.message : "Không thể chọn lại video."); }
    finally { setRelinkingAssetId(""); }
  };

  const chooseProcessingVideo = async (asset: MediaAsset) => {
    if (!selectedProject || asset.status !== "READY") return;
    if ((transcriptDirty || translationDirtyCount > 0) && !window.confirm("Bạn còn thay đổi chưa lưu trong lời thoại hoặc bản dịch. Đổi video sẽ bỏ phần đang nhập chưa lưu. Bạn muốn tiếp tục?")) return;
    setSavingProcessingSource(true); setMediaError(null);
    try {
      const source = await selectProcessingSource(selectedProject, asset.id, processingSource?.generation ?? 0);
      setProcessingSource(source);
      setSelectedMediaId(asset.id);
      setPlayingMediaId(asset.id);
    } catch (error) { setMediaError(error instanceof Error ? error.message : "Không thể chọn video xử lý."); }
    finally { setSavingProcessingSource(false); }
  };

  const translationCurrent = (context: { projectId: string; mediaId: string; revisionId: string; runId: string }) => {
    const selected = selectedContext.current;
    return selected.projectId === context.projectId && selected.mediaId === context.mediaId && acceptedTranscriptContext.current === context.revisionId
      && translationRun?.id === context.runId;
  };

  const beginTranslationEdit = async (source: "original" | "accepted") => {
    if (!translationRun || !translationEditor || !selectedProject || !selectedMediaId || !activeTranscriptAccepted?.id || !translationEditor.run_is_current) return;
    const context = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: activeTranscriptAccepted.id, runId: translationRun.id };
    setTranslationReviewError(null);
    try {
      const base = source === "accepted" ? translationEditor.accepted : null;
      const draft = translationEditor.draft ?? await createTranslationDraft(context.projectId, context.runId, base?.id ?? null);
      if (!translationCurrent(context) || draft.project_id !== context.projectId || draft.run_id !== context.runId || draft.status !== "DRAFT") return;
      setTranslationEditor((current) => current?.run_id === draft.run_id ? { ...current, draft } : current);
      translationBaselineRef.current = Object.fromEntries(draft.units.map((unit) => [unit.unit_id, unit.final_text]));
      translationEditsRef.current = {};
      setTranslationEdits({}); setTranslationDirtyCount(0);
      setTranslationEditSource(draft.source_kind === "ACCEPTED_REVISION" ? "accepted" : "original"); setTranslationShowDraft(true); setTranslationTab("original"); setTranscriptTab("original"); setTranslationEditing(true);
    } catch (error) { if (translationCurrent(context)) setTranslationReviewError(error instanceof Error ? error.message : "Không thể mở bản nháp để sửa."); }
  };

  const updateTranslationUnit = useCallback((unitId: string, text: string) => {
    const next = { ...translationEditsRef.current };
    if (text === translationBaselineRef.current[unitId]) delete next[unitId];
    else next[unitId] = text;
    translationEditsRef.current = next;
    const count = Object.keys(next).length;
    translationDirtyRef.current = count;
    setTranslationEdits(next); setTranslationDirtyCount(count);
  }, []);

  const cancelTranslationEdit = () => {
    if (translationDirtyCount > 0 && !window.confirm("Bạn có thay đổi bản dịch chưa lưu. Hủy chỉnh sửa sẽ bỏ các thay đổi này; bản nháp đã lưu và bản đã duyệt vẫn được giữ. Tiếp tục?")) return;
    translationEditsRef.current = {};
    translationDirtyRef.current = 0;
    clearAppWorkspaceSession(selectedProject, ["translation_edits", "translation_editing"]);
    setTranslationEdits({}); setTranslationDirtyCount(0); setTranslationEditing(false);
    setTranslationShowDraft(!!translationEditor?.draft);
  };

  const changeTranslationTab = (tab: "original" | "approved") => {
    if (tab === translationTab) return;
    if (translationDirtyCount > 0) {
      if (!window.confirm("Bạn có thay đổi bản dịch chưa lưu. Rời chế độ sửa sẽ bỏ phần chưa lưu; bản nháp đã lưu vẫn được giữ. Tiếp tục?")) return;
      translationEditsRef.current = {}; translationDirtyRef.current = 0;
      clearAppWorkspaceSession(selectedProject, ["translation_edits", "translation_editing"]);
      setTranslationEdits({}); setTranslationDirtyCount(0); setTranslationEditing(false);
      setTranslationShowDraft(!!translationEditor?.draft);
    }
    setTranslationTab(tab);
  };

  const changeContentVersion = (tab: "original" | "approved") => {
    if (tab === transcriptTab) return;
    if (transcriptDirty || transcriptEditing) {
      if (!window.confirm("Bạn có chỉnh sửa lời thoại chưa lưu. Rời chế độ sửa sẽ hủy phần chưa lưu; bản nháp đã lưu vẫn được giữ. Tiếp tục?")) return;
      installTranscript(savedTranscript.current); setTranscriptDirty(false); setTranscriptEditing(false);
    }
    changeTranslationTab(tab);
    setTranscriptTab(tab);
  };

  const saveAllTranslationEdits = async () => {
    const run = translationRun, draft = translationEditor?.draft;
    if (!run || !draft || !selectedProject || !selectedMediaId || !activeTranscriptAccepted?.id || !translationDirtyCount || !translationEditor?.run_is_current) return;
    const context = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: activeTranscriptAccepted.id, runId: run.id };
    const edits = Object.entries(translationEditsRef.current).map(([unit_id, text]) => ({ unit_id, text }));
    setTranslationSaving(true); setTranslationReviewError(null);
    try {
      const saved = await saveTranslationDraft(context.projectId, context.runId, draft.id, draft.lock_version, edits);
      if (!translationCurrent(context) || saved.id !== draft.id || saved.status !== "DRAFT") return;
      setTranslationEditor((current) => current?.run_id === context.runId ? { ...current, draft: saved } : current);
      translationBaselineRef.current = Object.fromEntries(saved.units.map((unit) => [unit.unit_id, unit.final_text]));
      translationEditsRef.current = {}; translationDirtyRef.current = 0;
      clearAppWorkspaceSession(context.projectId, ["translation_edits", "translation_editing"]);
      setTranslationEdits({}); setTranslationDirtyCount(0); setTranslationEditing(false); setTranslationShowDraft(true); setTranslationTab("original");
    } catch (error) { if (translationCurrent(context)) setTranslationReviewError(error instanceof Error ? error.message : "Không thể lưu bản nháp. Nội dung đang nhập vẫn được giữ."); }
    finally { setTranslationSaving(false); }
  };

  const approveTranslation = async () => {
    const run = translationRun, editor = translationEditor;
    if (!run || !editor || !selectedProject || !selectedMediaId || !activeTranscriptAccepted?.id || translationDirtyCount || !editor.run_is_current) return;
    const context = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: activeTranscriptAccepted.id, runId: run.id };
    setTranslationSaving(true); setTranslationReviewError(null);
    try {
      const draft = editor.draft;
      const acceptDraft = !!draft && translationTab === "original" && translationShowDraft;
      const accepted = acceptDraft
        ? await acceptTranslationDraft(context.projectId, context.runId, draft!.id, draft!.lock_version, editor.active_revision_id)
        : await acceptOriginalTranslation(context.projectId, context.runId, editor.active_revision_id);
      if (!translationCurrent(context) || accepted.project_id !== context.projectId || accepted.run_id !== context.runId || accepted.status !== "ACCEPTED") return;
      setTranslationEditor((current) => current?.run_id === context.runId ? { ...current, draft: acceptDraft ? null : current.draft, accepted, latest_accepted: accepted, active_revision_id: accepted.id, active_generation: current.active_generation + 1 } : current);
      setTranslationEditing(false); setTranslationShowDraft(false); setTranslationTab("approved"); setTranscriptTab("approved");
    } catch (error) { if (translationCurrent(context)) setTranslationReviewError(error instanceof Error ? error.message : "Không thể duyệt bản dịch."); }
    finally { setTranslationSaving(false); }
  };

  useEffect(() => {
    if (!translationDirtyCount && !transcriptDirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [translationDirtyCount, transcriptDirty]);

  const startASR = async () => {
    const source = mediaAssets.find((asset) => asset.id === selectedMediaId && asset.status === "READY");
    if (!selectedProject || !source) return;
    setStartingASR(true); setAsrError(null);
    try {
      const modelStatus = await fetchASRModels();
      const modelCached = modelStatus.items.find((item) => item.id === "base")?.cached ?? false;
      setAsrModelCached(modelCached);
      const job = await createASRJob(selectedProject, asrLanguage as "auto" | "en" | "zh", !modelCached);
      setAsrJobSourceId(source.id);
      setAsrJob(job);
      notifyProjectJobMutation();
    } catch (error) { notifyProjectJobMutation(); setAsrError(error instanceof Error ? error.message : "Không thể tạo ASR Job."); }
    finally { setStartingASR(false); }
  };

  const cancelASR = async () => {
    if (!asrJob) return;
    setAsrActionBusy(true);
    try { setAsrJob(await cancelLocalJob(asrJob.id, asrJob.project_id)); notifyProjectJobMutation(); }
    catch (error) { notifyProjectJobMutation(); setAsrError(error instanceof Error ? error.message : "Không thể hủy Job."); }
    finally { setAsrActionBusy(false); }
  };

  const retryASR = async () => {
    if (!asrJob) return;
    setAsrActionBusy(true); setAsrError(null);
    try { setAsrJob(await retryLocalJob(asrJob)); notifyProjectJobMutation(); }
    catch (error) { notifyProjectJobMutation(); setAsrError(error instanceof Error ? error.message : "Job chưa thể chạy lại."); }
    finally { setAsrActionBusy(false); }
  };

  const startTranslation = async (confirmRevision = false) => {
    if (!selectedProject || !activeTranscriptAccepted || !localTranslationStatus?.configured) return;
    if (confirmRevision && !window.confirm("Tạo Translation Run mới cho bản transcript đã duyệt hiện hành? Kết quả hiện có vẫn được giữ trong lịch sử.")) return;
    setStartingTranslation(true); setTranslationReviewError(null);
    const context = { projectId: selectedProject, mediaId: selectedMediaId, revisionId: activeTranscriptAccepted.id };
    try {
      const created = await createLocalTranslationJob(context.projectId, context.revisionId);
      notifyProjectJobMutation();
      if (selectedContext.current.projectId !== context.projectId || selectedContext.current.mediaId !== context.mediaId || acceptedTranscriptContext.current !== context.revisionId) return;
      setTranslationJob(created.job);
      if (created.run_id) setTranslationRun(await fetchTranslationRun(context.projectId, created.run_id));
    } catch (error) { notifyProjectJobMutation(); if (selectedContext.current.projectId === context.projectId && acceptedTranscriptContext.current === context.revisionId) setTranslationReviewError(error instanceof Error ? error.message : "Không thể bắt đầu dịch Local."); }
    finally { setStartingTranslation(false); }
  };

  const cancelTranslation = async () => {
    if (!translationJob) return;
    setTranslationActionBusy(true);
    try { setTranslationJob(await cancelLocalJob(translationJob.id, translationJob.project_id)); notifyProjectJobMutation(); }
    catch (error) { notifyProjectJobMutation(); setTranslationReviewError(error instanceof Error ? error.message : "Không thể hủy Job dịch."); }
    finally { setTranslationActionBusy(false); }
  };

  const retryTranslation = async () => {
    if (!translationJob) return;
    setTranslationActionBusy(true); setTranslationReviewError(null);
    try { setTranslationJob(await retryLocalJob(translationJob)); notifyProjectJobMutation(); }
    catch (error) { notifyProjectJobMutation(); setTranslationReviewError(error instanceof Error ? error.message : "Job dịch chưa thể chạy lại."); }
    finally { setTranslationActionBusy(false); }
  };

  const editTranscript = () => {
    setTranscriptTab("approved"); setTranslationTab("approved");
    if (transcriptRevision) {
      if (transcriptRevision.status === "ACCEPTED") {
        const existingDraft = transcriptRevisions.find((revision) => revision.run_id === transcriptRevision.run_id && revision.status === "DRAFT");
        if (existingDraft) {
          savedTranscript.current = existingDraft;
          setTranscriptRevision(existingDraft);
          setTranscriptDirty(false);
        }
      }
      setTranscriptEditing(true);
      if (transcriptRevision.status === "DRAFT") setTranscriptDirty(false);
      return;
    }
    if (!selectedRun || selectedRun.source_asset_id !== selectedMediaId || !selectedProject) return;
    const localDraft = sourceTranscriptDraft(selectedRun, selectedProject);
    savedTranscript.current = localDraft;
    cancelToOriginal.current = true;
    setTranscriptRevision(localDraft);
    setTranscriptEditing(true);
    setTranscriptDirty(false);
  };

  const updateTranscriptText = (rowId: string, text: string) => {
    if (!transcriptEditing || !transcriptRevision) return;
    const segments = transcriptRevision.segments.map((segment) => segment.row_id === rowId ? { ...segment, text } : segment);
    setTranscriptRevision({ ...transcriptRevision, segments });
    const baseline = savedTranscript.current?.segments ?? (transcriptRevision.id ? transcriptRevision.segments : []);
    setTranscriptDirty(segments.some((segment, index) => segment.text !== baseline[index]?.text));
  };

  const saveTranscript = async () => {
    if (!selectedProject || !transcriptRevision || !transcriptEditing || !transcriptDirty) return;
    setTranscriptSaving(true); setTranscriptError(null);
    try {
      let target = transcriptRevision;
      if (!target.id) {
        target = await createTranscriptDraft(selectedProject, { source_run_id: target.run_id });
      } else if (target.status === "ACCEPTED") {
        target = await createTranscriptDraft(selectedProject, { parent_revision_id: target.id });
      }
      const textByPosition = new Map(transcriptRevision.segments.map((segment) => [segment.position, segment.text]));
      const toSave = { ...target, segments: target.segments.map((segment) => ({ ...segment, text: textByPosition.get(segment.position) ?? segment.text })) };
      const saved = await saveTranscriptDraft(selectedProject, toSave);
      setTranscriptRevisions(await fetchTranscriptRevisions(selectedProject, selectedMediaId));
      installTranscript(saved);
      clearAppWorkspaceSession(selectedProject, ["transcript_revision", "transcript_editing", "transcript_dirty"]);
    } catch (error) { setTranscriptError(error instanceof Error ? error.message : "Không thể lưu nháp. Nội dung đang nhập vẫn được giữ."); }
    finally { setTranscriptSaving(false); }
  };

  const cancelTranscriptEdit = () => {
    const returnToOriginal = cancelToOriginal.current;
    installTranscript(returnToOriginal ? null : savedTranscript.current);
    setTranscriptTab(returnToOriginal ? "original" : "approved"); setTranslationTab(returnToOriginal ? "original" : "approved");
    clearAppWorkspaceSession(selectedProject, ["transcript_revision", "transcript_editing", "transcript_dirty"]);
  };

  const acceptTranscript = async () => {
    if (!selectedProject || transcriptEditing || transcriptDirty) return;
    if (transcriptRevision?.status === "ACCEPTED") return;
    if (!transcriptRevision && (!selectedRun || selectedRun.source_asset_id !== selectedMediaId || !selectedRun.segments.length)) return;
    setTranscriptSaving(true); setTranscriptError(null);
    try {
      const draft = transcriptRevision?.id && transcriptRevision.status === "DRAFT"
        ? transcriptRevision
        : await createTranscriptDraft(selectedProject, { source_run_id: selectedRun!.id });
      const expectedActive = transcriptRevisions.find((revision) => revision.is_active)?.id ?? null;
      const accepted = await acceptTranscriptRevision(selectedProject, draft, expectedActive);
      setTranscriptRevisions(await fetchTranscriptRevisions(selectedProject, selectedMediaId));
      installTranscript(accepted);
      clearAppWorkspaceSession(selectedProject, ["transcript_revision", "transcript_editing", "transcript_dirty"]);
      setTranscriptTab("original"); setTranslationTab("original");
    } catch (error) { setTranscriptError(error instanceof Error ? error.message : "Không thể duyệt lời thoại. Bản nháp đã lưu vẫn được giữ."); }
    finally { setTranscriptSaving(false); }
  };

  const seekToTimestamp = (assetId: string, startUs: number) => {
    const timeSeconds = startUs / 1_000_000;
    if (playingMediaId === assetId && videoRef.current?.readyState && videoRef.current.readyState >= 1) {
      videoRef.current.currentTime = timeSeconds;
      void videoRef.current.play().catch(() => undefined);
      return;
    }
    pendingSeek.current = { assetId, timeSeconds };
    setPlayingMediaId(assetId);
  };

  const translationSeekRef = useRef<(startUs: number) => void>(() => undefined);
  translationSeekRef.current = (startUs) => { if (translationRun) seekToTimestamp(translationRun.source_asset_id, startUs); };
  const onTranslationSeek = useCallback((startUs: number) => translationSeekRef.current(startUs), []);

  const seekToSegment = (run: ASRRun, startUs: number) => {
    seekToTimestamp(run.source_asset_id, startUs);
  };

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();

    const poll = async () => {
      if (cancelled) return;
      await check(controller.signal);
      if (!cancelled) timer = setTimeout(poll, 4000);
    };

    void poll();
    return () => {
      cancelled = true;
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [check, retryCount]);

  return (
    <main className={`desktop-app ${route.page === "home" ? "page-home" : `page-workspace hub-active-${workspaceHub}${videoPanelCollapsed ? " video-collapsed" : ""}`}`}>
      <header className="topbar">
        <a className="brand" href="#/home" onClick={(event) => { event.preventDefault(); navigate({ page: "home" }); }} aria-label="AutoDub Local · Trang chủ">
          <span className="brand-mark">AD</span><span>AutoDub <span className="brand-light">Local</span></span>
        </a>
        <div className="topbar-right"><span className={`connection-pill connection-${connection.state}`} role="status"><i />{connection.state === "online" ? "Backend cục bộ" : connection.state === "checking" ? "Đang kết nối" : "Mất kết nối"}</span>
          {connection.state === "offline" ? <button type="button" className="text-button" onClick={() => setRetryCount((count) => count + 1)}>Thử kết nối lại</button> : null}
          <button type="button" className="icon-button" aria-label="Cài đặt Project" title="Cài đặt Project" onClick={() => { if (route.page === "workspace") setProjectInfoOpen(true); }}>⚙</button>
        </div>
      </header>

      {route.page === "home" ? <section className="home-page" aria-labelledby="home-title">
        <div className="home-heading"><div><p className="eyebrow">LOCAL VIDEO WORKSPACE</p><h1 id="home-title">Dự án của tôi</h1><p className="muted">Tiếp tục dự án đang làm hoặc bắt đầu từ video mới.</p></div>
          <button type="button" className="primary-button" disabled={connection.state !== "online"} onClick={openCreateProject}><span aria-hidden="true">＋</span> Tạo Project</button>
        </div>
        <div className="home-summary"><div><span>Project</span><strong>{projects.length}</strong></div><div><span>Đang chạy</span><strong>{projects.reduce((sum, item) => sum + (item.active_job_count ?? 0), 0)}</strong></div><div><span>Tác vụ đã ghi</span><strong>{projects.reduce((sum, item) => sum + (item.job_count ?? 0), 0)}</strong></div></div>
        {projectError ? <p className="project-error" role="alert">{projectError}</p> : null}
        <div className="home-toolbar"><h2>Đã lưu <span>{homeProjects.length}</span></h2><div className="home-filters"><label className="search-box"><span aria-hidden="true">⌕</span><input aria-label="Tìm Project hoặc video" placeholder="Tìm Project hoặc video" value={homeQuery} onChange={(event) => setHomeQuery(event.target.value)} /></label><label className="visually-hidden" htmlFor="home-sort">Sắp xếp Project</label><select id="home-sort" value={homeSort} onChange={(event) => setHomeSort(event.target.value as "recent" | "name")}><option value="recent">Mới cập nhật</option><option value="name">Tên A–Z</option></select></div></div>
        {!projectsLoaded && connection.state !== "offline" ? <div className="empty-card" role="status">Đang tải Project đã lưu…</div> : homeProjects.length ? <div className="project-grid">{homeProjects.map((project) => <article className="project-card" key={project.id}>
          <button type="button" className="project-card-open" onClick={() => openProject(project)} aria-label={`Mở Project ${project.name}`}>
            <div className="project-thumb" aria-hidden="true"><span>▧</span>{project.source_duration_us ? <small>{formatDuration(project.source_duration_us)}</small> : null}</div>
            <div className="project-card-body"><div className="project-card-title"><h3>{project.name}</h3><span className={`status-dot ${project.source_status === "READY" ? "is-ready" : project.active_job_count ? "is-active" : ""}`} /></div>
              <p className="project-source">{project.source_display_name ?? "Chưa chọn video nguồn"}</p><div className="project-card-meta"><span>{project.source_mode ?? "Project trống"}</span><span>{project.job_count ?? 0} tác vụ</span></div>
              <div className="project-card-foot"><span>Cập nhật {formatDate(project.updated_at)}</span><strong>Mở dự án&nbsp; →</strong></div>
            </div>
          </button>
          <button type="button" className="project-menu" title="Thông tin Project" aria-label={`Thông tin ${project.name}`} onClick={() => { setInfoProject(project); setProjectInfoOpen(true); }}>···</button>
        </article>)}</div> : <div className="empty-card"><span className="empty-icon">▧</span><h2>{homeQuery ? "Không tìm thấy Project" : "Chưa có Project"}</h2><p>{homeQuery ? "Thử tìm theo tên Project hoặc video nguồn." : "Chọn video để tạo Project. Project chỉ được tạo sau khi video được kiểm tra."}</p></div>}
      </section> : <>
      <section className="workspace-header"><button type="button" className="back-home" onClick={() => navigate({ page: "home" })}>← <span>Trang chủ</span></button><div className="workspace-project-title"><h1>{projects.find((item) => item.id === selectedProject)?.name ?? "Đang mở Project…"}</h1></div><button type="button" className="secondary-button" onClick={() => { setInfoProject(projects.find((item) => item.id === selectedProject) ?? null); setProjectInfoOpen(true); }}>Thông tin Project</button></section>
      <nav className="hub-nav" aria-label="Các khu vực làm việc">
        {["Lời thoại & Dịch", "Giọng đọc & Đồng bộ", "Xuất video", "Nhật ký tác vụ"].map((label, index) => <button key={label} type="button" className={workspaceHub === index ? "active" : ""} aria-current={workspaceHub === index ? "page" : undefined} onClick={() => switchHub(index)}><span className="hub-number">0{index + 1}</span><span>{label}</span>{index === 3 && projectJobs.some((job) => ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(job.status)) ? <i className="nav-active-dot" /> : null}</button>)}
      </nav>
      <div className="workspace-grid">
        <aside className="video-panel" aria-label="Video nguồn">
          <div className="video-panel-heading"><strong>VIDEO NGUỒN</strong><button type="button" className="text-button" onClick={() => setVideoPanelCollapsed((value) => !value)} aria-label={videoPanelCollapsed ? "Mở rộng video" : "Thu gọn video"} title={videoPanelCollapsed ? "Mở rộng video" : "Thu gọn video"}>{videoPanelCollapsed ? "›" : "‹"}</button><button type="button" className="text-button manage-source" onClick={() => { setInfoProject(projects.find((item) => item.id === selectedProject) ?? null); setProjectInfoOpen(true); }}>Đổi video</button></div>
          {(() => { const asset = mediaAssets.find((item) => item.id === selectedMediaId && item.status === "READY"); return asset ? <><video ref={videoRef} key={`${selectedProject}:${asset.id}`} controls preload="metadata" src={mediaStreamUrl(selectedProject, asset.id)} onLoadedMetadata={() => { const pending = pendingSeek.current; if (pending?.assetId === asset.id && videoRef.current) { videoRef.current.currentTime = pending.timeSeconds; pendingSeek.current = null; void videoRef.current.play().catch(() => undefined); } else if (videoRef.current) { const saved = Number(sessionStorage.getItem(`autodub:video-time:${selectedProject}:${asset.id}`) ?? "0"); if (Number.isFinite(saved) && saved >= 0 && saved < videoRef.current.duration) videoRef.current.currentTime = saved; } }} onTimeUpdate={() => { if (videoRef.current) { const currentTime = videoRef.current.currentTime; setVideoPlayheadUs(Math.round(currentTime * 1_000_000)); sessionStorage.setItem(`autodub:video-time:${selectedProject}:${asset.id}`, String(currentTime)); } }} onError={() => { setMediaError("Trình duyệt không phát được video này. Codec có thể chưa được hỗ trợ; hãy thử MP4/H.264."); void refreshMedia(selectedProject); }}>Video không phát được.</video><div className="video-facts"><span>{asset.metadata.width} × {asset.metadata.height}</span><span>{formatDuration(asset.metadata.duration_us)}</span><span>{asset.mode}</span></div><div className={`video-source-status ${processingSource?.status === "READY" ? "is-ready" : ""}`}>{processingSource?.status === "READY" ? "● Nguồn sẵn sàng" : processingSource?.status === "MISSING" ? "● Thiếu nguồn" : "● Đang xác minh nguồn"}</div></> : <div className="video-empty"><span>▧</span><strong>{importJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(importJob.status) ? "Đang chuẩn bị video" : "Chưa có video nguồn"}</strong><small>{importJob ? `${importJob.status}${importJob.progress?.phase ? ` · ${importJob.progress.phase}` : ""}` : "Chọn video trong Thông tin Project để bắt đầu."}</small>{!importJob || ["FAILED", "CANCELLED", "INTERRUPTED"].includes(importJob.status) ? <button type="button" onClick={() => { setInfoProject(projects.find((item) => item.id === selectedProject) ?? null); setProjectInfoOpen(true); }}>Chọn video nguồn</button> : null}</div>; })()}
          <div className="video-panel-foot"><span>{mediaAssets.find((item) => item.id === selectedMediaId)?.display_name ?? "Video chưa chọn"}</span><span>{videoPlayheadUs ? formatDuration(videoPlayheadUs) : "00:00:00"}</span></div>
        </aside>
        <div ref={workspaceContentRef} className={`workspace-content hub-${workspaceHub}`} onScroll={(event) => { if (selectedProject) sessionStorage.setItem(`autodub:hub-scroll:${selectedProject}:${workspaceHub}`, String(event.currentTarget.scrollTop)); }}>

      <section className="workspace-card" aria-label="Project processing workspace">
        <div className="workspace-heading">
          <div><p className="eyebrow">WORKSPACE</p><h2>Khởi đầu gọn gàng.</h2></div>
          <span className="stage-label">LOCAL DATA · CORE-01A</span>
        </div>
        <div className="stage-list">
          <div className="stage-item stage-current"><span className="stage-icon">01</span><span><strong>Kết nối cục bộ</strong><small>Backend và giao diện đang được kiểm tra</small></span><span className="stage-state">{connection.state === "online" ? "READY" : "CHECKING"}</span></div>
          <div className="project-manager">
            {projectError ? <p className="project-error" role="alert">{projectError}</p> : null}
            {projects.length ? <>
              <ul className="project-list">{projects.map((project) => <li key={project.id}><span><strong>{project.name}</strong><small>{project.status} · {new Date(project.created_at).toLocaleString()}</small></span><code>{project.id}</code><button type="button" disabled={!!importJob&&["QUEUED","RUNNING","CANCEL_REQUESTED"].includes(importJob.status)} onClick={()=>void retireProject(project)}>Xóa Project</button></li>)}</ul>
              <div className="media-import">
                {sourceManagement ? <section className="source-management" aria-label="Quản lý video nguồn">
                <div className="source-management-head"><div><strong>Quản lý video nguồn</strong><small>Thay đổi nguồn có thể làm kết quả xử lý hiện hành hết hiệu lực.</small></div><button type="button" className="text-button" onClick={() => setSourceManagement(false)}>Đóng</button></div>
                <label htmlFor="import-mode">Chế độ lưu nguồn mới</label>
                <select id="import-mode" value={importMode} onChange={(event) => setImportMode(event.target.value as "COPY" | "LINK")}><option value="LINK">LINK · Giữ nguyên file gốc</option><option value="COPY">COPY · Sao chép vào Project</option></select>
                <button type="button" onClick={() => void startImport()} disabled={!selectedProject || mediaAssets.length > 0 || selectingMedia || connection.state !== "online"}>{selectingMedia ? "Đang mở hộp thoại…" : "Chọn video nguồn"}</button>
                {mediaAssets.length > 0 ? <p className="hint">Project chỉ có một video nguồn hiện hành. Xóa video khỏi Project trước khi nhập video khác; file nguồn trên máy sẽ được giữ nguyên.</p> : null}
                {importJob ? <p role="status">Nhập video · {importJob.status}{importJob.error_code ? ` · ${importJob.error_code}` : ""}</p> : null}
                {mediaError ? <p className="project-error" role="alert">{mediaError}</p> : null}
                <ul className="media-list">{mediaAssets.map((asset) => <li key={asset.id} data-asset-id={asset.id}>
                  <strong>{asset.display_name}</strong>
                  <span>{asset.status} · {asset.mode} · {(asset.file_size / 1024 / 1024).toFixed(1)} MB · {(asset.metadata.duration_us / 1_000_000).toFixed(2)} s</span>
                  <span>{asset.metadata.container} · {asset.metadata.width}×{asset.metadata.height} · {asset.metadata.video_codec} · {asset.metadata.audio_streams ? `${asset.metadata.audio_streams} audio stream(s)` : "không có audio"}{asset.metadata.frame_rate ? ` · ${asset.metadata.frame_rate} fps` : ""}</span>
                  <div className="media-actions">
                    <button type="button" disabled={asset.status !== "READY"} onClick={() => setPlayingMediaId(asset.id)}>Phát video</button>
                    <button type="button" disabled={asset.status !== "READY" || savingProcessingSource || selectedMediaId === asset.id} onClick={() => void chooseProcessingVideo(asset)}>{selectedMediaId === asset.id ? "Đang sử dụng để xử lý" : "Chọn làm video xử lý"}</button>
                    {asset.mode === "LINK" && asset.status !== "READY" ? <button type="button" disabled={relinkingAssetId === asset.id} onClick={() => void startRelink(asset)}>{relinkingAssetId === asset.id ? "Đang chọn lại…" : "Chọn lại video"}</button> : null}
                    <button type="button" disabled={!!importJob&&["QUEUED","RUNNING","CANCEL_REQUESTED"].includes(importJob.status)} onClick={()=>void retireMedia(asset)}>Xóa video khỏi Project</button>
                    <small>ID: {asset.id}</small>
                  </div>
                </li>)}</ul>
                </section> : null}
                <HubErrorBoundary hubId="01" hubName="Lời thoại & Dịch" projectId={selectedProject} active={workspaceHub === 0} onHome={() => navigate({ page: "home" })}>
                <section className="hub1-workspace" aria-label="Lời thoại và bản dịch">
                  <header className="hub1-toolbar">
                    <div className="hub1-stage-status"><strong>LỜI THOẠI &amp; DỊCH</strong><span>ASR · {selectedRun?.status === "READY" ? `${selectedRun.segments.length} câu` : selectedRun?.status === "NO_SPEECH" ? "Không có lời thoại" : asrResultState === "LOADING" ? "Đang tải kết quả" : asrResultState === "RESOLVED_STALE" ? "Kết quả không còn hiện hành" : asrResultState === "RETRYABLE_ERROR" ? "Chưa tải được kết quả" : asrJob?.status === "RUNNING" ? "Đang nhận diện" : "Chưa nhận diện"}</span><span>Translation · {!localTranslationStatus?.configured ? "AI Local chưa sẵn sàng" : translationJob?.status === "RUNNING" ? `${translationPhaseLabel(translationJob.progress?.phase)} ${translationJob.progress?.completed_units ?? 0}/${translationJob.progress?.total_units ?? 0}` : translationRun?.status === "READY" ? `${translationRun.units.filter((unit) => unit.final_text).length}/${translationRun.units.length} câu` : translationRun ? translationStatusLabel(translationRun.status) : "Chưa dịch"}{translationJob?.progress?.batch_limit ? ` · Batch ${translationJob.progress.batch_limit}` : ""}{translationJob?.progress?.fallback_reason ? ` · giảm batch: ${translationFallbackLabel(translationJob.progress.fallback_reason)}` : ""}</span></div>
                    <div className="hub1-actions">
                      {!selectedRun || selectedRun.source_asset_id !== selectedMediaId ? <button type="button" className="primary-button" disabled={!selectedProject || !selectedMediaId || processingSource?.status !== "READY" || startingASR || connection.state !== "online" || (!!asrJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(asrJob.status))} onClick={() => void startASR()}>{startingASR ? "Đang chuẩn bị…" : !asrModelCached ? "Tải và tiếp tục" : "Nhận diện lời thoại"}</button> : null}
                      {asrJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(asrJob.status) ? <button type="button" className="secondary-button" disabled={asrActionBusy} onClick={() => void cancelASR()}>{asrActionBusy ? "Đang hủy…" : "Hủy nhận diện"}</button> : null}
                      {asrJob && ["FAILED", "INTERRUPTED"].includes(asrJob.status) && asrJob.retry_available && selectedMediaId === asrJobSourceId ? <button type="button" className="secondary-button" disabled={asrActionBusy} onClick={() => void retryASR()}>{asrActionBusy ? "Đang gửi…" : "Thử lại nhận diện"}</button> : null}
                      {transcriptEditing ? <><button type="button" className="secondary-button" disabled={transcriptSaving} onClick={cancelTranscriptEdit}>Hủy sửa lời thoại</button><button type="button" className="primary-button" disabled={!transcriptDirty || transcriptSaving} onClick={() => void saveTranscript()}>{transcriptSaving ? "Đang lưu…" : "Lưu lời thoại"}</button></> : selectedRun?.segments.length ? <button type="button" className="secondary-button" disabled={transcriptSaving} onClick={editTranscript}>Sửa lời thoại</button> : null}
                      {(!activeTranscriptAccepted || transcriptRevision?.status === "DRAFT") && selectedRun?.segments.length && !transcriptEditing ? <button type="button" className="secondary-button" disabled={transcriptSaving || !!transcriptRevision?.segments.some((segment) => segment.coverage_status !== "REVIEWED")} onClick={() => void acceptTranscript()}>{transcriptSaving ? "Đang duyệt…" : "Duyệt lời thoại"}</button> : null}
                      {translationJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(translationJob.status) ? <button type="button" className="secondary-button" disabled={translationActionBusy} onClick={() => void cancelTranslation()}>{translationActionBusy ? "Đang hủy…" : "Hủy dịch"}</button> : null}
                      {translationJob && ["FAILED", "INTERRUPTED"].includes(translationJob.status) && translationJob.retry_available ? <button type="button" className="secondary-button" disabled={translationActionBusy} onClick={() => void retryTranslation()}>{translationActionBusy ? "Đang gửi…" : "Thử lại dịch"}</button> : null}
                      {(!translationRun || translationRun.status !== "READY" || translationEditor?.accepted && translationEditor.run_is_current) ? <button type="button" className="primary-button" disabled={startingTranslation || !activeTranscriptAccepted || !localTranslationStatus?.configured || ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(translationJob?.status ?? "") || translationDirtyCount > 0 || translationSaving} onClick={() => void startTranslation(translationRun?.status === "READY")}>{startingTranslation ? "Đang tạo Job…" : translationRun?.status === "READY" ? "Dịch lại" : "Dịch sang tiếng Việt"}</button> : null}
                    {translationEditing ? <><button type="button" className="secondary-button" disabled={translationSaving} onClick={cancelTranslationEdit}>Hủy sửa bản dịch</button><button type="button" className="primary-button" disabled={!translationDirtyCount || translationSaving} onClick={() => void saveAllTranslationEdits()}>{translationSaving ? "Đang lưu…" : "Lưu bản dịch"}</button></> : translationEditor?.run_is_current && translationRun?.status === "READY" ? <><button type="button" className="secondary-button" disabled={translationSaving} onClick={() => void beginTranslationEdit(translationEditor.accepted ? "accepted" : "original")}>Sửa bản dịch</button><button type="button" className="primary-button" disabled={translationSaving} onClick={() => void approveTranslation()}>Duyệt bản dịch</button></> : null}
                    </div>
                    {(asrJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(asrJob.status) || translationJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(translationJob.status)) ? <div className="hub1-live-status" role="status">{asrJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(asrJob.status) ? `Nhận diện · ${asrJob.status === "RUNNING" ? asrPhaseLabel(asrJob.progress?.phase) : asrJob.status}` : null}{asrJob && translationJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(translationJob.status) ? " · " : null}{translationJob && ["QUEUED", "RUNNING", "CANCEL_REQUESTED"].includes(translationJob.status) ? `Dịch ${translationJob.progress?.completed_units ?? 0}/${translationJob.progress?.total_units ?? 0} Unit · Batch ${translationJob.progress?.batch_limit ?? "—"}${translationJob.progress?.fallback_reason ? ` · ${translationFallbackLabel(translationJob.progress.fallback_reason)}` : ""}` : null}</div> : null}
                    {transcriptDirty || translationDirtyCount > 0 ? <div className="hub1-live-status" role="status">Có chỉnh sửa chưa lưu · {transcriptDirty ? "lời thoại" : ""}{transcriptDirty && translationDirtyCount ? " · " : ""}{translationDirtyCount ? `${translationDirtyCount} câu dịch` : ""}</div> : null}
                    {translationJob?.status === "FAILED" ? <div className="hub1-live-status is-error" role="alert">Dịch thất bại · đã giữ lại các câu được xác minh thành công.{translationJob.error_code ? ` ${translationJob.error_code}` : ""}</div> : null}
                  </header>
                  <div className="hub1-version-selector" role="tablist" aria-label="Phiên bản lời thoại và bản dịch">
                    <button type="button" role="tab" aria-selected={transcriptTab === "original"} onClick={() => changeContentVersion("original")}>Bản gốc</button>
                    <button type="button" role="tab" aria-selected={transcriptTab === "approved"} disabled={!hasApprovedLineage && transcriptRevision?.status !== "DRAFT" && !transcriptEditing} title={!activeTranscriptAccepted && transcriptRevision?.status !== "DRAFT" && !transcriptEditing ? "Chưa có transcript được duyệt hiện hành." : !hasApprovedLineage && transcriptRevision?.status !== "DRAFT" && !transcriptEditing ? "Chưa có bản dịch được duyệt cho lineage này." : undefined} onClick={() => changeContentVersion("approved")}>{transcriptEditing ? "Bản nháp đang sửa" : transcriptRevision?.status === "DRAFT" ? "Bản nháp" : "Bản đã duyệt"}</button>
                    {transcriptTab === "approved" && !hasApprovedLineage ? <small>{!activeTranscriptAccepted ? "Chưa có transcript được duyệt hiện hành." : "Chưa có bản dịch cùng lineage được duyệt."}</small> : null}
                  </div>
                <section className="asr-panel" aria-label="Nhận diện lời thoại">
                  <h3>Nhận diện lời thoại</h3>
                  {selectedMediaId && processingSource?.status !== "READY" ? <p className="project-error" role="alert">{processingSource?.status === "MISSING" ? "Không tìm thấy video nguồn. Dùng Chọn lại video nếu đây là file LINK." : "Video đã thay đổi hoặc chưa sẵn sàng. Kiểm tra trạng thái trong danh sách video rồi thử lại."}</p> : null}
                  <details className="asr-advanced"><summary>Tùy chọn nhận diện</summary><label htmlFor="asr-language">Ngôn ngữ lời nói trong video</label><small>Bản dịch ở bước sau mặc định là Tiếng Việt.</small><select id="asr-language" value={asrLanguage} onChange={(event) => setAsrLanguage(event.target.value)}><option value="auto">Tự động nhận diện</option><option value="en">Tiếng Anh</option><option value="zh">Tiếng Trung</option></select>{!asrModelCached ? <p role="note">Cần tải dữ liệu nhận diện giọng nói (khoảng 145 MB) cho lần sử dụng đầu tiên.</p> : null}</details>
                  {asrResultState === "LOADING" && asrJob?.status === "READY" ? <p className="hub1-live-status" role="status">Nhận diện hoàn tất. Đang tải kết quả transcript…</p> : null}
                  {asrResultState === "RESOLVED_STALE" ? <p className="project-error" role="status">Nhận diện đã hoàn tất nhưng kết quả không còn phù hợp với video hiện tại.</p> : null}
                  {asrResultState === "NO_VALID_RESULT" && asrJob?.status === "READY" ? <p className="project-error" role="status">Job đã hoàn tất nhưng không tìm thấy transcript hiện hành hợp lệ cho video này.</p> : null}
                  {asrError ? <div className="project-error" role="alert">{asrResultState === "RETRYABLE_ERROR" ? "Không tải được kết quả nhận diện. Kết quả gốc vẫn được bảo toàn. " : ""}{asrError}{asrResultState === "RETRYABLE_ERROR" ? <> <button type="button" className="secondary-button" onClick={() => setAsrRetryNonce((value) => value + 1)}>Thử tải kết quả lại</button></> : null}</div> : null}
                  <section className="transcript-editor" aria-label="Kiểm tra lời thoại">
                    <header><div><h3>Kiểm tra lời thoại</h3><small>{mediaAssets.find((asset) => asset.id === selectedMediaId)?.display_name ?? "Chưa chọn video"}</small></div>
                      {selectedRun?.status === "READY" ? <span className="transcript-state transcript-ready">Đã nhận diện</span> : null}
                    </header>
                    <div ref={hub1TableRef} className="translation-table-scroll unified-content-scroll" onScroll={(event) => { if (selectedProject && selectedMediaId) sessionStorage.setItem(`autodub:hub1-table-scroll:${selectedProject}:${selectedMediaId}`, String(event.currentTarget.scrollTop)); }}><table className="translation-table unified-content-table"><thead><tr><th>#</th><th>Thời gian (start–end)</th><th>Lời thoại gốc</th><th>Bản dịch tiếng Việt</th></tr></thead><tbody>
                      {contentUsesTranslation ? visibleTranslationUnits.map((unit, index) => <tr key={unit.unit_id} className={playingMediaId === translationRun?.source_asset_id && unit.start_us <= videoPlayheadUs && videoPlayheadUs < unit.end_us ? "transcript-segment-active" : ""}>
                        <td>{index + 1}</td><td><button type="button" className="translation-timestamp" onClick={() => onTranslationSeek(unit.start_us)}>{formatSeconds(unit.start_us)}–{formatSeconds(unit.end_us)} s</button></td><td className="translation-source-text">{unit.source_text}</td>
                        <td>{visibleTranslationEditable ? <textarea aria-label={`Bản dịch câu ${index + 1}`} rows={2} value={translationEdits[unit.unit_id] ?? unit.final_text} onChange={(event) => updateTranslationUnit(unit.unit_id, event.target.value)} /> : <p className="transcript-readonly-text">{unit.final_text || "—"}</p>}</td>
                      </tr>) : contentTranscriptSegments.map((segment, index) => <tr key={segment.key} className={transcriptTab === "approved" && playingMediaId === approvedViewRevision?.source_asset_id && segment.startUs <= videoPlayheadUs && videoPlayheadUs < segment.endUs ? "transcript-segment-active" : ""}>
                        <td>{index + 1}</td><td><button type="button" className="translation-timestamp" onClick={() => transcriptTab === "original" && selectedRun ? seekToSegment(selectedRun, segment.startUs) : approvedViewRevision ? seekToTimestamp(approvedViewRevision.source_asset_id, segment.startUs) : undefined}>{formatSeconds(segment.startUs)}–{formatSeconds(segment.endUs)} s</button></td>
                        <td>{segment.editable ? <textarea aria-label={`Lời thoại câu ${index + 1}`} rows={2} value={segment.text} onChange={(event) => updateTranscriptText(segment.sourceId, event.target.value)} /> : <p className="transcript-readonly-text">{segment.text}</p>}</td><td>{(() => { const unit = originalTranslationBySegmentId.get(segment.sourceId); return unit ? visibleTranslationEditable ? <textarea aria-label={`Bản dịch câu ${index + 1}`} rows={2} value={translationEdits[unit.unit_id] ?? unit.final_text} onChange={(event) => updateTranslationUnit(unit.unit_id, event.target.value)} /> : <p className="transcript-readonly-text">{unit.final_text || "—"}</p> : <span className="empty-translation">—</span>; })()}</td>
                      </tr>)}
                      {!contentUsesTranslation && !contentTranscriptSegments.length ? <tr><td colSpan={4} className="content-empty">{transcriptTab === "original" ? "Chưa có lời thoại. Chạy nhận diện để tạo nội dung cần kiểm tra." : "Chưa có bản lời thoại cho phiên bản này."}</td></tr> : null}
                      {contentUsesTranslation && !visibleTranslationUnits.length ? <tr><td colSpan={4} className="content-empty">Chưa có Unit dịch cho phiên bản lời thoại hiện hành.</td></tr> : null}
                    </tbody></table></div>
                    {transcriptTab === "original" ? <>
                      {selectedRun?.project_id === selectedProject && selectedRun.source_asset_id === selectedMediaId ? <>
                        <p>{selectedRun.status === "NO_SPEECH" ? "Không tìm thấy lời thoại; không tạo Segment giả." : "Kết quả nhận diện gốc · chỉ đọc"}</p>
                      </> : <p>Chưa có transcript cho video này. Chạy nhận diện để tạo nội dung cần kiểm tra.</p>}
                    </> : <>
                      {approvedViewRevision?.status === "DRAFT" ? <p role="status">Bản nháp chưa duyệt · {transcriptEditing && transcriptDirty ? "Có thay đổi chưa lưu" : "Thời điểm được giữ nguyên"}</p> : null}
                      {approvedViewRevision?.status === "ACCEPTED" && approvedViewRevision.is_current && !transcriptEditing ? <p role="status">Đã duyệt · Bản hiện hành</p> : null}
                      {!approvedViewRevision ? <p>Chưa có bản lời thoại được duyệt. Có thể sửa hoặc duyệt nguyên bản trong tab Bản gốc.</p> : null}
                    </>}
                    {transcriptError ? <p className="project-error" role="alert">{transcriptError}</p> : null}
                  </section>
                </section>
                  <section className="translation-panel" aria-label="Dịch lời thoại">
                    <header><div><h3>Dịch lời thoại</h3><small>Ngôn ngữ đích: Tiếng Việt</small></div>
                      {translationRun ? <span className={`transcript-state transcript-${translationRun.status.toLowerCase()}`}>{translationStatusLabel(translationRun.status)}</span> : null}
                    </header>

                    {translationRun?.status === "READY" && translationEditor ? <>
                      {!translationEditor.run_is_current ? <p role="status">Kết quả thuộc nguồn cũ. Có thể xem, nhưng không thể sửa hoặc duyệt làm đầu vào hiện hành.</p> : null}
                      {showingDraftTranslation ? <p role="status" className="translation-draft-notice">Bản nháp đã lưu · Chưa được duyệt · {translationEditSource === "accepted" ? "Dựa trên bản đã duyệt trước đó" : "Dựa trên kết quả bản dịch gốc"}</p> : null}
                      {showingAcceptedTranslation && !translationEditor.accepted ? <p role="status">Chưa có bản dịch được duyệt cho TranslationRun hiện hành. Bản nháp chưa phải đầu vào chính thức cho bước tạo giọng đọc.</p> : null}
                      {!visibleTranslationUnits.length && !showingAcceptedTranslation ? <p role="status">Đang tải trạng thái bản dịch…</p> : null}
                    </> : translationRun && ["FAILED", "REVIEW_REQUIRED", "WAITING_FOR_QUOTA"].includes(translationRun.status) ? <p>Bản dịch chưa hoàn tất. Kết quả đã lưu giữ lại các câu đã xác minh.</p> : translationRun?.status === "READY" ? <p role="status">Đang tải bản dịch gốc và trạng thái bản nháp…</p> : null}
                    {translationReviewError ? <p role="alert" className="project-error">{translationReviewError}</p> : null}
                  </section>
                </section>
                </HubErrorBoundary>
                </div>
            </> : <p className="project-empty">{connection.state === "online" ? "Chưa có Project được lưu." : "Danh sách cần kết nối backend."}</p>}
          </div>
        </div>
      </section>
        <section hidden={workspaceHub !== 1} className="hub-panel voice-hub" aria-labelledby="voice-hub-title">
          <HubErrorBoundary hubId="02" hubName="Giọng đọc & Đồng bộ" projectId={selectedProject} active={workspaceHub === 1} onHome={() => navigate({ page: "home" })}>
          <div className="audio-hub-heading"><span id="voice-hub-title">HUB 02 · AUDIO</span><span>SYNC · ADAPTIVE BALANCED</span></div>
          <div className="audio-subtabs" role="tablist" aria-label="Công đoạn Hub 02">
            <button type="button" role="tab" aria-selected={audioHubTab === "tts"} onClick={() => setAudioHubTab("tts")}>01 · Tạo giọng</button>
            <button type="button" role="tab" aria-selected={audioHubTab === "sync"} onClick={() => setAudioHubTab("sync")}>02 · Đồng bộ</button>
          </div>
          <div className="audio-subpanel" role="tabpanel" hidden={audioHubTab !== "tts"}>
            <TTSPanel key={`${selectedProject}:${translationEditor?.accepted?.id ?? "history"}`} projectId={selectedProject} active={workspaceHub === 1} visible={audioHubTab === "tts" && workspaceHub === 1} revision={translationEditor?.accepted ?? undefined} isCurrent={!!translationEditor?.run_is_current && !!translationEditor.accepted?.is_active} locked={translationEditing || translationDirtyCount > 0 || translationSaving} jobs={selectedProjectJobs} jobTrackingFresh={projectJobsFresh} onJobMutation={notifyProjectJobMutation} />
          </div>
          <div className="audio-subpanel" role="tabpanel" hidden={audioHubTab !== "sync"}>
            <SyncPanel key={`${selectedProject}:sync`} projectId={selectedProject} active={workspaceHub === 1} visible={audioHubTab === "sync" && workspaceHub === 1} locked={translationEditing || translationDirtyCount > 0 || translationSaving} jobs={selectedProjectJobs} jobTrackingFresh={projectJobsFresh} onJobMutation={notifyProjectJobMutation} onSeekSource={(startUs) => { if (processingSource?.media_asset_id) seekToTimestamp(processingSource.media_asset_id, startUs); }} />
          </div>
          </HubErrorBoundary>
        </section>

        <section hidden={workspaceHub !== 2} className="hub-panel render-hub" aria-label="Hub 03 · Xuất video"><HubErrorBoundary hubId="03" hubName="Xuất video" projectId={selectedProject} active={workspaceHub === 2} onHome={() => navigate({ page: "home" })}><div className="hub-panel-heading"><div><p className="eyebrow">HUB 03 · OUTPUT</p></div><span className="status-chip status-muted">RENDER · PRODUCTION JOB</span></div>
          <RenderPanel key={selectedProject} projectId={selectedProject} online={connection.state === "online"} active={workspaceHub === 2} jobs={selectedProjectJobs} onJobMutation={notifyProjectJobMutation} />
          </HubErrorBoundary>
        </section>

        <section hidden={workspaceHub !== 3} className="hub-panel activity-hub" aria-labelledby="activity-title"><HubErrorBoundary hubId="04" hubName="Nhật ký tác vụ" projectId={selectedProject} active={workspaceHub === 3} onHome={() => navigate({ page: "home" })}><div className="hub-panel-heading"><div><p className="eyebrow">HUB 04 · LỊCH SỬ CỤC BỘ</p><h2 id="activity-title">Nhật ký tác vụ</h2><p>Thời gian lấy từ các lần thực thi đã lưu của Project này.</p></div><span className={`connection-pill connection-${connection.state}`}><i />{connection.state === "online" ? "Cục bộ" : "Ngoại tuyến"}</span></div>
          <div className="activity-total"><span title="Tổng thời lượng các khoảng tác vụ thực thi; không tính thời gian chờ hoặc thao tác giữa các công đoạn. Khoảng chạy chồng lấn chỉ tính một lần.">Tổng thời gian xử lý thực tế<small>Tổng thời lượng thực thi, không tính thời gian chờ; khoảng chồng lấn chỉ tính một lần.</small></span><strong>{formatDuration(projectJobSummary?.runtime_us)}</strong></div>
          <div className="activity-table-wrap"><table className="activity-table"><thead><tr><th>Công đoạn</th><th>Bắt đầu</th><th>Kết thúc</th><th>Thời gian chạy</th><th>Kết quả</th></tr></thead><tbody>
            {activityStages.map((stage) => { const statusLabel: Record<string, string> = { RUNNING: "Đang chạy", READY: "Hoàn tất", FAILED: "Thất bại", CANCELLED: "Đã hủy", INTERRUPTED: "Gián đoạn", QUEUED: "Đang chờ", CANCEL_REQUESTED: "Đang hủy" }; const expanded = Boolean(expandedActivityStages[selectedProject]?.[stage.kind]); return <Fragment key={stage.kind}><tr key={stage.kind} className={`activity-stage-row activity-${stage.status.toLowerCase()}`}><td><button type="button" className="activity-stage-toggle" aria-expanded={expanded} onClick={() => setExpandedActivityStages((value) => ({ ...value, [selectedProject]: { ...value[selectedProject], [stage.kind]: !value[selectedProject]?.[stage.kind] } }))}>{expanded ? "▾" : "▸"} {stage.name}</button>{stage.latest.retry_available && ["FAILED", "INTERRUPTED"].includes(stage.status) ? <button type="button" className="activity-retry" onClick={() => void retryLocalJob(stage.latest).then(notifyProjectJobMutation).catch(notifyProjectJobMutation)}>Thử lại</button> : null}</td><td>{formatActivityClock(stage.startedAt)}</td><td>{formatActivityClock(stage.endedAt)}</td><td>{formatElapsedMs(stage.elapsedMs)}</td><td><span className="activity-result">{stage.status === "READY" ? "✓ " : stage.status === "FAILED" ? "! " : stage.status === "CANCELLED" ? "Ⅱ " : stage.active ? "● " : "○ "}{statusLabel[stage.status] ?? stage.status}</span></td></tr>
              {expanded ? <tr key={`${stage.kind}-attempts`} className="activity-attempt-row"><td colSpan={5}><ul>{stage.attempts.map((attempt) => <li key={attempt.id}><span>Lần {attempt.attempt_no} · {attempt.status}</span><span>{formatActivityClock(attempt.started_at)} → {formatActivityClock(attempt.ended_at)}</span>{attempt.error_code ? <details><summary>Chi tiết lỗi</summary><code>{attempt.error_code}</code></details> : null}</li>)}{stage.jobs.filter((item) => item.error_code).map((item) => <li key={item.id}><span>Kết quả Job · {item.status}</span><details><summary>Chi tiết lỗi</summary><code>{item.error_code}</code></details></li>)}</ul></td></tr> : null}</Fragment>; })}
            {!activityStages.length ? <tr><td colSpan={5} className="activity-empty">Chưa có công đoạn nào được ghi nhận.</td></tr> : null}
          </tbody></table></div>
          {projectJobs.length < projectJobTotal ? <button type="button" className="load-older-jobs" disabled={loadingOlderJobs} onClick={() => void loadOlderJobs()}>{loadingOlderJobs ? "Đang tải…" : "Tải thêm lịch sử cũ hơn"} · {projectJobs.length}/{projectJobTotal}</button> : null}
          </HubErrorBoundary></section>
        </div>
      </div>
      <footer className="workspace-statusbar"><div className="status-main"><i className={activeProjectJob ? "is-active" : ""} /><span>{activeProjectJob ? `${activeProjectJob.kind} · ${activeProjectJob.status}` : "Không có tác vụ đang chạy"}</span>{activeProjectJob?.progress?.phase ? <small>{activeProjectJob.progress.phase}</small> : null}{activeProjectJob?.attempt?.started_at ? <small>{formatDuration(Math.max(0, Date.now() - Date.parse(activeProjectJob.attempt.started_at)) * 1000)}</small> : null}{activeProjectJob?.progress?.fraction != null ? <progress max={1} value={activeProjectJob.progress.fraction} /> : null}</div><div><span>{hasUnsavedEdits ? "Có chỉnh sửa chưa lưu" : "Đã lưu cục bộ"}</span><button type="button" onClick={() => switchHub(3)}>Nhật ký tác vụ</button></div></footer>
      </>}

      {createOpen ? <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget && !creatingVideoProject) { setCreateOpen(false); setPreflight(null); } }}><section className="dialog create-dialog" role="dialog" aria-modal="true" aria-labelledby="create-title"><header><div><p className="eyebrow">PROJECT / NEW</p><h2 id="create-title">Tạo Project mới</h2></div><button type="button" className="icon-button" aria-label="Đóng" disabled={creatingVideoProject} onClick={() => { setCreateOpen(false); setPreflight(null); }}>×</button></header><p className="muted">Chọn video và kiểm tra thông tin trước khi tạo Project.</p>
        <label htmlFor="create-project-name">Tên Project</label><input id="create-project-name" value={createName} onChange={(event) => setCreateName(event.target.value)} maxLength={120} placeholder="Đặt tên Project" />
        <div className="preflight-card">{preflight ? <><div className="preflight-head"><strong>{preflight.display_name}</strong><button type="button" className="text-button" disabled={preflightBusy} onClick={() => void selectProjectVideo()}>Đổi video</button></div><dl><div><dt>Thời lượng</dt><dd>{formatDuration(preflight.metadata.duration_us)}</dd></div><div><dt>Kích thước</dt><dd>{preflight.metadata.width} × {preflight.metadata.height}</dd></div><div><dt>FPS</dt><dd>{preflight.metadata.frame_rate ?? "—"}</dd></div><div><dt>Dung lượng</dt><dd>{(preflight.file_size / 1024 / 1024).toFixed(1)} MB</dd></div><div><dt>Container / codec</dt><dd>{preflight.metadata.container} · {preflight.metadata.video_codec}</dd></div><div><dt>Âm thanh</dt><dd>{preflight.metadata.audio_streams ? `${preflight.metadata.audio_streams} luồng` : "Không có luồng âm thanh"}</dd></div></dl>{!preflight.metadata.audio_streams ? <p className="warning-note">Video không có âm thanh. Nhận diện lời thoại sẽ không thể chạy nếu không có track audio.</p> : null}</> : <div className="preflight-empty"><span>▧</span><strong>{preflightBusy ? "Đang mở bộ chọn video…" : "Chưa chọn video"}</strong><p>File sẽ được kiểm tra bằng FFprobe. Chưa tạo Project hoặc sao chép file.</p><button type="button" disabled={preflightBusy || connection.state !== "online"} onClick={() => void selectProjectVideo()}>{preflightBusy ? "Đang mở…" : "Chọn video"}</button></div>}</div>
        <label htmlFor="create-mode">Chế độ lưu video</label><select id="create-mode" value={createMode} onChange={(event) => setCreateMode(event.target.value as "COPY" | "LINK")}><option value="LINK">LINK · Giữ file ở vị trí hiện tại</option><option value="COPY">COPY · Sao chép vào thư mục Project</option></select><small className="field-help">LINK không sao chép file. COPY cần đủ dung lượng cho một bản sao.</small>
        {createError ? <p className="project-error" role="alert">{createError}</p> : null}<footer><button type="button" className="secondary-button" disabled={creatingVideoProject} onClick={() => { setCreateOpen(false); setPreflight(null); }}>Hủy</button><button type="button" className="primary-button" disabled={!createName.trim() || !preflight || creatingVideoProject || connection.state !== "online"} onClick={() => void createWithVideo()}>{creatingVideoProject ? "Đang tạo Project…" : "Tạo và mở Project"}</button></footer></section></div> : null}

      {projectInfoOpen && infoProject ? <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setProjectInfoOpen(false); }}><section className="dialog project-info-dialog" role="dialog" aria-modal="true" aria-labelledby="project-info-title"><header><div><p className="eyebrow">PROJECT / SETTINGS</p><h2 id="project-info-title">{infoProject.name}</h2></div><button type="button" className="icon-button" aria-label="Đóng" onClick={() => setProjectInfoOpen(false)}>×</button></header><p className="muted">Thông tin và video nguồn. Xóa Project chỉ gỡ dữ liệu khỏi ứng dụng; file nguồn và audio đã tạo không bị xóa.</p>
        <div className="info-facts"><div><span>Trạng thái</span><strong>{infoProject.status}</strong></div><div><span>Cập nhật</span><strong>{formatDate(infoProject.updated_at)}</strong></div><div><span>Tác vụ đã lưu</span><strong>{infoProject.job_count ?? 0}</strong></div></div>
        {infoProject.id === selectedProject && mediaAssets.map((asset) => <div className="managed-asset" key={asset.id}><strong>{asset.display_name}</strong><span>{asset.status} · {asset.mode} · {formatDuration(asset.metadata.duration_us)} · {asset.metadata.width} × {asset.metadata.height}</span><div>{asset.id === selectedMediaId ? <span className="status-chip">ĐANG XỬ LÝ</span> : <button type="button" className="secondary-button" disabled={asset.status !== "READY"} onClick={() => void chooseProcessingVideo(asset)}>Chọn làm nguồn xử lý</button>}{asset.mode === "LINK" && asset.status !== "READY" ? <button type="button" className="secondary-button" onClick={() => void startRelink(asset)}>Chọn lại file LINK</button> : null}<button type="button" className="danger-button" onClick={() => void retireMedia(asset)}>Gỡ video khỏi Project</button></div></div>)}
        {infoProject.id === selectedProject && !mediaAssets.length ? <div className="source-empty"><strong>Chưa có video nguồn</strong><p>Chọn video bằng Windows picker. Import tạo Job thật và giữ tiến độ khi chuyển Hub.</p><label htmlFor="info-import-mode">Chế độ lưu<select id="info-import-mode" value={importMode} onChange={(event) => setImportMode(event.target.value as "COPY" | "LINK")}><option value="LINK">LINK · Giữ nguyên file</option><option value="COPY">COPY · Tạo bản sao</option></select></label><button type="button" className="primary-button" disabled={selectingMedia || connection.state !== "online"} onClick={() => void startImport()}>{selectingMedia ? "Đang mở bộ chọn…" : "Chọn video nguồn"}</button></div> : null}
        <footer><button type="button" className="danger-button" disabled={(infoProject.active_job_count ?? 0) > 0} title={(infoProject.active_job_count ?? 0) ? "Hãy chờ Job kết thúc trước khi xóa Project." : undefined} onClick={() => void retireProject(infoProject)}>Xóa Project</button><button type="button" className="secondary-button" onClick={() => { setProjectInfoOpen(false); setSourceManagement(true); if (route.page !== "workspace") navigate({ page: "workspace", projectId: infoProject.id, hub: 0 }); }}>Quản lý video</button><button type="button" className="primary-button" onClick={() => setProjectInfoOpen(false)}>Đóng</button></footer></section></div> : null}
    </main>
  );
}
