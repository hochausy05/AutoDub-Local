import { useEffect, useMemo, useRef, useState } from "react";
import type { TranslationRevision } from "../api/media";
import { cancelTTSJob, createTTSPreview, createTTSRun, fetchTTSActivity, fetchTTSPreview, fetchTTSRun, fetchTTSEngine, retryTTSJob, ttsAudioUrl, ttsPreviewUrl, type TTSEngine, type TTSHistory, type TTSRun } from "../api/tts";

const speeds = Array.from({ length: 15 }, (_, index) => (80 + index * 5) / 100);
const activeJobs = new Set(["QUEUED", "RUNNING", "CANCEL_REQUESTED"]);

function seconds(us?: number | null) { return us == null ? "—" : `${(us / 1_000_000).toFixed(2)} s`; }
function unitStatus(status: string) {
  const labels: Record<string, string> = { QUEUED: "Đang chờ", RUNNING: "Đang tạo", READY: "Sẵn sàng", FAILED: "Lỗi", REVIEW_REQUIRED: "Cần kiểm tra", CANCELLED: "Đã hủy", STALE: "Hết hiệu lực" };
  return labels[status] ?? status;
}

function engineStatus(code: string) {
  const messages: Record<string, string> = {
    tts_python_unavailable: "Chưa cấu hình Python VieNeu (AUTODUB_VIENEU_PYTHON).",
    tts_model_cache_unavailable: "Chưa tìm thấy thư mục cache (AUTODUB_VIENEU_CACHE).",
    tts_model_files_missing: "Cache thiếu model v3 Turbo hoặc tokenizer MOSS đã ghim.",
    tts_cuda_unavailable: "CUDA không khởi tạo được.",
    tts_sdk_version_unsupported: "Yêu cầu VieNeu SDK 3.8.7.",
    tts_dependency_missing: "Môi trường VieNeu thiếu thư viện.",
    tts_gpu_busy: "GPU đang được AutoDub sử dụng. Kiểm tra lại sau khi tác vụ kết thúc.",
    tts_runtime_ownership_failed: "Không thể giám sát tiến trình VieNeu trên Windows.",
    tts_runtime_start_failed: "VieNeu không nạp được model. Kiểm tra cache và môi trường Python.",
    tts_runtime_timeout: "VieNeu quá thời gian chờ.",
    tts_cuda_oom: "CUDA đã hết bộ nhớ ở kích thước batch nhỏ nhất.",
    tts_translation_gpu_cleanup_blocked: "AutoDub chưa xác nhận tiến trình dịch đã nhả GPU.",
    tts_engine_identity_changed: "Môi trường VieNeu đã thay đổi. Kiểm tra engine và tạo Job mới.",
    tts_tempo_processor_changed: "Phiên bản FFmpeg đã thay đổi. Hãy tạo Job mới.",
    tts_waveform_invalid: "VieNeu trả về waveform không hợp lệ cho câu này.",
    tts_audio_silent: "Audio không có tín hiệu đủ để xác minh giọng đọc.",
    tts_audio_corrupt: "Không đọc được file audio.",
    tts_media_tools_unavailable: "Cần FFmpeg và FFprobe để kiểm tra audio.",
    tts_provider_retired: "Tác vụ cũ đã dừng khi chuyển sang VieNeu.",
    job_cancelled: "Tác vụ đã hủy.",
  };
  return messages[code] ?? code;
}

function readTtsWorkspace(projectId: string) {
  try { return JSON.parse(sessionStorage.getItem(`autodub:tts-workspace:${projectId}`) ?? "null") as { voice?: string; rate?: number; batch?: number } | null; }
  catch { return null; }
}

export function TTSPanel({ projectId, revision, isCurrent, locked, active = true }: { projectId: string; revision?: TranslationRevision; isCurrent: boolean; locked: boolean; active?: boolean }) {
  const [restored] = useState(() => readTtsWorkspace(projectId));
  const [engine, setEngine] = useState<TTSEngine | null>(null);
  const [engineError, setEngineError] = useState("");
  const [history, setHistory] = useState<TTSHistory[]>([]);
  const [voice, setVoice] = useState(restored?.voice ?? "Hải Đăng");
  const [rate, setRate] = useState(restored?.rate ?? 1.2);
  const [batch, setBatch] = useState(restored?.batch ?? 16);
  const [error, setError] = useState("");
  const [run, setRun] = useState<TTSRun | null>(null);
  const [previewArtifact, setPreviewArtifact] = useState("");
  const [previewJob, setPreviewJob] = useState("");
  const [previewNeedsManual, setPreviewNeedsManual] = useState(false);
  const [remoteBatchActive, setRemoteBatchActive] = useState(false);
  const [busy, setBusy] = useState(false);
  const player = useRef<HTMLAudioElement>(null);
  const previewContext = useRef("");
  const settingsLoaded = useRef(Boolean(restored));
  const activityLocked = busy || !!previewJob || remoteBatchActive || (!!run && activeJobs.has(run.job_status));

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    void fetchTTSActivity(projectId).then((activity) => {
      if (stopped) return;
      setHistory(activity.history);
      if (!settingsLoaded.current) {
        setVoice(activity.settings.voice);
        setRate(activity.settings.speed);
        setBatch(activity.settings.batch_size);
        settingsLoaded.current = true;
      }
      setRemoteBatchActive(!!activity.run && activeJobs.has(activity.run.job_status));
      setRun(activity.run);
      if (activity.preview) setPreviewJob(activity.preview.job_id);
    }).catch((cause) => { if (!stopped) setError(cause instanceof Error ? cause.message : "Không tải được lịch sử audio."); });
    return () => { stopped = true; };
  }, [active, projectId, revision?.id]);

  async function checkEngine(refresh = false) {
    setEngineError("");
    try { setEngine(await fetchTTSEngine(refresh)); }
    catch (cause) { setEngineError(cause instanceof Error ? cause.message : "Không kết nối được VieNeu."); }
  }

  useEffect(() => { if (active) void checkEngine(); }, [active]);

  useEffect(() => {
    if (!active || (!remoteBatchActive && !previewJob && !(run && activeJobs.has(run.job_status)))) return;
    let stopped = false;
    let timer: number | undefined;
    const poll = async () => {
      try {
        if (stopped) return;
        const activity = await fetchTTSActivity(projectId);
        if (stopped) return;
        const activeRun = activity.run && activeJobs.has(activity.run.job_status);
        setRemoteBatchActive(!!activeRun);
        setHistory(activity.history);
        if (activity.run) setRun(activity.run);
        if (activity.preview) {
          setPreviewJob(activity.preview.job_id);
          setVoice(activity.preview.config.voice); setRate(activity.preview.config.speed); setBatch(activity.preview.config.batch_size);
        }
        const observedPreview = previewJob || activity.preview?.job_id;
        if (observedPreview) {
          const result = await fetchTTSPreview(projectId, observedPreview);
          if (stopped) return;
          if (result.job.status === "READY" && result.artifact_id) { previewContext.current=`${projectId}:${voice}:${rate}`; setPreviewArtifact(result.artifact_id); setPreviewJob(""); }
          else if (result.job.status === "READY") { setError("Preview hoàn tất nhưng chưa có artifact audio để phát."); setPreviewJob(""); }
          else if (["FAILED", "CANCELLED", "INTERRUPTED"].includes(result.job.status)) {
            if (result.job.status !== "CANCELLED") setError(result.job.error_code
              ? engineStatus(result.job.error_code)
              : "Không tạo được audio nghe thử.");
            setPreviewJob("");
          }
        }
      } catch (cause) {
        if (!stopped) setError(cause instanceof Error ? cause.message : "Mất kết nối khi theo dõi TTS; trạng thái vẫn được giữ khóa.");
      }
      if (!stopped && (remoteBatchActive || previewJob || (run && activeJobs.has(run.job_status)))) timer = window.setTimeout(() => void poll(), 900);
    };
    timer = window.setTimeout(() => void poll(), 300);
    return () => { stopped = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [active, projectId, revision?.id, previewJob, remoteBatchActive, run?.id, run?.job_status, voice, rate]);

  useEffect(() => { if (!active) player.current?.pause(); }, [active]);
  useEffect(() => { try { sessionStorage.setItem(`autodub:tts-workspace:${projectId}`, JSON.stringify({ voice, rate, batch })); } catch { /* keep in-memory preferences */ } }, [projectId, voice, rate, batch]);

  const counts = run?.progress;
  const hasWork = !!run && activeJobs.has(run.job_status);
  const canPreview = !!engine?.ready && engine.voices.some((item) => item.id === voice) && !activityLocked;
  const canGenerate = canPreview && !!revision && isCurrent && !locked && revision.status === "ACCEPTED" && revision.units.length > 0;
  const voiceOptions = useMemo(() => engine?.voices.map((item) => <option key={item.id} value={item.id}>{item.label}</option>), [engine]);
  const config = { voice, speed: rate, batch_size: batch };

  async function loadHistory(id: string) {
    if (!id) return;
    setError("");
    try { setRun(await fetchTTSRun(projectId, id)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không tải được lần tạo giọng."); }
  }

  useEffect(() => {
    if (!previewArtifact || !player.current) return;
    if (previewContext.current !== `${projectId}:${voice}:${rate}`) return;
    const audio = player.current;
    audio.pause(); audio.src = ttsPreviewUrl(projectId, previewArtifact); audio.load();
    void audio.play().then(() => setPreviewNeedsManual(false)).catch(() => setPreviewNeedsManual(true));
  }, [projectId, previewArtifact, voice, rate]);

  function clearPreviewAudio() {
    previewContext.current="";
    setPreviewArtifact(""); setPreviewNeedsManual(false);
    if (player.current) { player.current.pause(); player.current.removeAttribute("src"); player.current.load(); }
  }

  async function preview() {
    if (!canPreview) return;
    setBusy(true); setError(""); clearPreviewAudio();
    try {
      const result = await createTTSPreview(projectId, config);
      if (result.cached && result.artifact_id) { previewContext.current=`${projectId}:${voice}:${rate}`; setPreviewArtifact(result.artifact_id); }
      else if (result.job?.id) setPreviewJob(result.job.id);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Không tạo được audio nghe thử."); }
    finally { setBusy(false); }
  }
  async function generate() {
    if (!canGenerate || !revision) return;
    setBusy(true); setError("");
    try { const result = await createTTSRun(projectId, revision, config); setRun(result.status); setHistory((await fetchTTSActivity(projectId)).history); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không tạo được giọng đọc."); }
    finally { setBusy(false); }
  }
  async function cancel() {
    if (!run) return;
    setBusy(true);
    try { await cancelTTSJob(projectId, run.producer_job_id); setRun(await fetchTTSRun(projectId, run.id)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không hủy được Job."); }
    finally { setBusy(false); }
  }
  async function retry() {
    if (!run) return;
    setBusy(true);
    try { if (run.job_status !== "FAILED" && run.job_status !== "INTERRUPTED") return; await retryTTSJob(projectId, run.producer_job_id, run.job_status); setRun(await fetchTTSRun(projectId, run.id)); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không thử lại được các câu lỗi."); }
    finally { setBusy(false); }
  }
  async function cancelPreview() {
    if (!previewJob) return;
    setBusy(true);
    try { await cancelTTSJob(projectId, previewJob); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không hủy được nghe thử."); }
    finally { setBusy(false); }
  }
  function play(url: string) {
    const audio = player.current;
    if (!audio) return;
    audio.pause(); audio.src = url; audio.load(); void audio.play().catch(() => setError("Trình duyệt không phát được audio này."));
  }

  return <section className="tts-panel" aria-labelledby="tts-title">
    <h3 id="tts-title">Tạo giọng đọc</h3>
    <p role="status">VieNeu Local Engine · {engine?.ready ? "Model v3 Turbo có trong cache · CUDA sẵn sàng" : engine?.error_code ? engineStatus(engine.error_code) : "Đang kiểm tra model và CUDA…"}</p>
    <button type="button" className="text-button" disabled={activityLocked} onClick={() => void checkEngine(true)}>Kiểm tra lại engine</button>
    <div className="tts-controls">
      <label>Giọng đọc <select value={voice} onChange={(event) => { setVoice(event.target.value); clearPreviewAudio(); }} disabled={!engine?.ready || activityLocked}>{voiceOptions}</select></label>
      <label>Tốc độ <select value={rate} onChange={(event) => { setRate(Number(event.target.value)); clearPreviewAudio(); }} disabled={activityLocked}>
        {speeds.map((speed) => <option key={speed} value={speed}>{speed.toFixed(2)}×</option>)}
      </select></label>
      <label>Batch Size <select value={batch} disabled={activityLocked} onChange={(event) => setBatch(Number(event.target.value))}>
        {Array.from({ length: 16 }, (_, index) => <option key={index + 1} value={index + 1}>{index + 1}</option>)}
      </select></label>
      <button type="button" disabled={!canPreview} onClick={() => void preview()}>{previewJob ? "Đang tạo nghe thử…" : "Nghe thử"}</button>
      {previewJob ? <button type="button" disabled={busy} onClick={() => void cancelPreview()}>Hủy nghe thử</button> : null}
      <button type="button" disabled={!canGenerate || !!previewJob} onClick={() => void generate()}>{busy && !hasWork ? "Đang chuẩn bị…" : "Tạo giọng đọc"}</button>
    </div>
    {previewArtifact && previewNeedsManual ? <button type="button" className="text-button" onClick={() => play(ttsPreviewUrl(projectId, previewArtifact))}>Phát nghe thử</button> : null}
    {engineError ? <p role="alert" className="project-error">{engineError}</p> : null}
    {history.length > 0 ? <label>Lần tạo giọng <select value={run?.id ?? ""} disabled={activityLocked} onChange={(event) => void loadHistory(event.target.value)}>
      <option value="" disabled>Chọn lần tạo giọng</option>
      {history.map((item) => <option key={item.id} value={item.id}>{new Date(item.created_at).toLocaleString("vi-VN")} · {item.adapter_version.startsWith("vieneu-") ? "VieNeu" : "MP3 lịch sử"}</option>)}
    </select></label> : null}
    {!isCurrent ? <p role="status">Bản dịch đã duyệt không còn hiện hành. Hãy tải lại trạng thái bản dịch trước khi tạo giọng.</p> : null}
    {error ? <p role="alert" className="project-error">{error}</p> : null}
    {run ? <>
      {run.translation_revision_id !== revision?.id || !isCurrent || (run.status === "READY" && !run.is_active)
        ? <p role="status">Audio lịch sử của lần tạo giọng này.</p> : null}
      <p role="status">{counts?.ready_units ?? 0}/{counts?.total_units ?? 0} câu sẵn sàng · {counts?.reused_units ?? 0} câu dùng lại · {counts?.running_units ?? 0} đang tạo · {counts?.queued_units ?? 0} đang chờ · {counts?.failed_units ?? 0} lỗi</p>
      {hasWork ? <button type="button" disabled={busy} onClick={() => void cancel()}>Hủy tạo giọng</button> : null}
      {["FAILED", "INTERRUPTED"].includes(run.job_status) && run.retry_available && run.translation_revision_id === revision?.id && isCurrent ? <button type="button" disabled={busy} title={run.retry_block_reason ?? undefined} onClick={() => void retry()}>{busy ? "Đang gửi yêu cầu…" : "Thử lại các đoạn lỗi"}</button> : null}
      <div className="tts-table-scroll"><table className="tts-table"><thead><tr><th>Thời gian</th><th>Lời thoại gốc</th><th>Bản dịch đã duyệt</th><th>Thời lượng audio</th><th>Trạng thái</th><th>Nghe</th></tr></thead><tbody>
        {run.units.map((unit) => <tr key={unit.unit_id}><td>{seconds(unit.start_us)}–{seconds(unit.end_us)}</td><td>{unit.source_text}</td><td>{unit.accepted_text}</td><td>{seconds(unit.artifact?.duration_us)}</td><td>{unitStatus(unit.status)}{unit.error_code && unit.status !== "CANCELLED" ? ` · ${engineStatus(unit.error_code)}` : ""}</td><td><button type="button" disabled={unit.status !== "READY" || !unit.artifact} onClick={() => play(ttsAudioUrl(projectId, run.id, unit.unit_id))}>Nghe</button></td></tr>)}
      </tbody></table></div>
    </> : null}
    <audio ref={player} className="tts-audio-player" controls preload="none" aria-label="Phát audio giọng đọc" />
  </section>;
}
