import { useEffect, useMemo, useRef, useState } from "react";
import type { ProjectJob } from "../api/media";
import { approveSyncPlan, createSyncJob, fetchSyncPlan, fetchSyncPlans, fetchSyncStatus, patchSyncPlan, syncAudioUrl, type SyncPlan, type SyncPlanSummary, type SyncPolicy, type SyncStatus } from "../api/sync";
import { fetchCurrentTTSRun, type TTSRun } from "../api/tts";

type Manual = { audio: number; video: number; offsetMs: number };
const running = new Set(["QUEUED", "RUNNING", "CANCEL_REQUESTED"]);
const initialPolicy: SyncPolicy = { normal_max_audio_rate_centi: 145, normal_min_video_rate_centi: 85,
  extended_limits_enabled: false, extended_max_audio_rate_centi: 150, extended_min_video_rate_centi: 75,
  max_gap_usage_us: 500_000, video_balance_weight_milli: 500 };

function readSyncWorkspace(projectId: string) {
  try { return JSON.parse(sessionStorage.getItem(`autodub:sync-workspace:${projectId}`) ?? "null") as { policy?: SyncPolicy; selectedPlanId?: string; manual?: Record<string, Manual>; expandedSettings?: boolean } | null; }
  catch { return null; }
}

const seconds = (value?: number | null) => value == null ? "—" : `${(value / 1_000_000).toFixed(2)}s`;
const actionName: Record<string, string> = { KEEP_ORIGINAL: "Giữ nguyên", USE_GAP: "Dùng khoảng trống", AUDIO_TEMPO_ONLY: "Chỉnh tốc độ giọng", VIDEO_SLOWDOWN_ONLY: "Làm chậm hình", BALANCED_AUDIO_VIDEO: "Cân bằng giọng + hình", CONFLICT: "Cần xử lý" };
const errorName: Record<string, string> = { sync_inputs_not_ready: "Cần video, bản dịch đã duyệt và TTS VieNeu hiện hành.", sync_source_unavailable: "Video nguồn chưa sẵn sàng.", sync_tts_run_not_current: "Lần tạo giọng chưa hiện hành.", sync_audio_artifact_missing: "Thiếu audio đã xác minh ở một hoặc nhiều Unit.", sync_translation_revision_stale: "Bản dịch đã duyệt không còn hiện hành.", sync_source_changed: "Video nguồn đã thay đổi; hãy xác minh lại nguồn." };

export function SyncPanel({ projectId, onSeekSource, locked, active = true, visible = true, jobs = [], jobTrackingFresh = false, onJobMutation }: { projectId: string; onSeekSource: (startUs: number) => void; locked: boolean; active?: boolean; visible?: boolean; jobs?: ProjectJob[]; jobTrackingFresh?: boolean; onJobMutation?: () => void }) {
  const [restored] = useState(() => readSyncWorkspace(projectId));
  const [policy, setPolicy] = useState(restored?.policy ?? initialPolicy);
  const [status, setStatus] = useState<SyncStatus | null>(null);
  const [readinessState, setReadinessState] = useState<"CHECKING" | "READY" | "BLOCKED" | "ERROR">("CHECKING");
  const [history, setHistory] = useState<SyncPlanSummary[]>([]);
  const [plan, setPlan] = useState<SyncPlan | null>(null);
  const [selectedPlanId, setSelectedPlanId] = useState(restored?.selectedPlanId ?? "");
  const [tts, setTts] = useState<TTSRun | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expandedSettings, setExpandedSettings] = useState(restored?.expandedSettings ?? false);
  const [manual, setManual] = useState<Record<string, Manual>>(restored?.manual ?? {});
  const [manualDirty, setManualDirty] = useState(false);
  const manualDirtyRef = useRef(false);
  const [submittedSyncJobId, setSubmittedSyncJobId] = useState("");
  const player = useRef<HTMLAudioElement>(null);
  const lastHandledTtsJob = useRef("");
  const lastHandledSyncJob = useRef("");
  const refreshSequence = useRef(0);
  const submitLock = useRef(false);
  const idempotencyKey = useRef<string | null>(null);
  const projectContext = useRef(projectId);
  projectContext.current = projectId;

  useEffect(() => { try { sessionStorage.setItem(`autodub:sync-workspace:${projectId}`, JSON.stringify({ policy, selectedPlanId, manual, expandedSettings })); } catch { /* keep in-memory workspace state */ } }, [projectId, policy, selectedPlanId, manual, expandedSettings]);

  async function refresh(preferLatest = false, producingJobId?: string) {
    const sequence = ++refreshSequence.current;
    const [nextStatus, nextHistory, nextTts] = await Promise.all([fetchSyncStatus(projectId), fetchSyncPlans(projectId), fetchCurrentTTSRun(projectId)]);
    if (sequence !== refreshSequence.current || projectContext.current !== projectId) return;
    setStatus(nextStatus); setHistory(nextHistory); setTts(nextTts);
    setReadinessState(nextStatus.readiness.ready ? "READY" : "BLOCKED");
    const targetId = producingJobId
      ? nextHistory.find((entry) => entry.job_id === producingJobId)?.id
      : preferLatest ? nextHistory[0]?.id : (selectedPlanId || nextStatus.current_plan?.id || nextHistory[0]?.id);
    if (targetId) {
      const loaded = await fetchSyncPlan(projectId, targetId);
      if (sequence !== refreshSequence.current || projectContext.current !== projectId) return;
      if (!manualDirtyRef.current) {
        setPlan(loaded); setSelectedPlanId(targetId);
        const overrides: Record<string, Manual> = {};
        for (const unit of loaded.plan.units) if (unit.manual_override) overrides[unit.unit_id] = {
          audio: unit.audio_rate_centi, video: Math.round(100 * unit.video_rate_numerator / unit.video_rate_denominator),
          offsetMs: Math.round(unit.manual_offset_us / 1000),
        };
        setManual(overrides); setManualDirty(false); manualDirtyRef.current = false;
      }
    }
  }

  useEffect(() => {
    if (!active) return;
    let live = true;
    setReadinessState((current) => current === "READY" || current === "BLOCKED" ? current : "CHECKING");
    void refresh().catch((cause) => {
      if (!live || projectContext.current !== projectId) return;
      setReadinessState("ERROR"); setError(cause instanceof Error ? cause.message : "Không tải được trạng thái đồng bộ.");
    });
    return () => { live = false; ++refreshSequence.current; };
  }, [active, projectId]);

  const latestSyncJob = useMemo(() => jobs.filter((job) => job.kind === "adaptive_sync")
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0] ?? null, [jobs]);
  const latestTtsJob = useMemo(() => jobs.filter((job) => job.kind === "vieneu_batch")
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0] ?? null, [jobs]);
  useEffect(() => {
    if (!active) return;
    const terminal = (job: ProjectJob | null) => !!job && !running.has(job.status);
    const ttsKey = terminal(latestTtsJob) ? `tts:${latestTtsJob!.id}:${latestTtsJob!.status}` : "";
    const syncKey = terminal(latestSyncJob) ? `sync:${latestSyncJob!.id}:${latestSyncJob!.status}` : "";
    const revalidate = (jobId?: string) => void refresh(false, jobId).catch((cause) => {
      if (projectContext.current === projectId) {
        setReadinessState("ERROR"); setError(cause instanceof Error ? cause.message : "Không tải được kết quả đồng bộ.");
      }
    });
    if (ttsKey && ttsKey !== lastHandledTtsJob.current) {
      lastHandledTtsJob.current = ttsKey; revalidate();
    }
    if (syncKey && syncKey !== lastHandledSyncJob.current) {
      lastHandledSyncJob.current = syncKey;
      if (latestSyncJob?.id === submittedSyncJobId) setSubmittedSyncJobId("");
      revalidate(latestSyncJob?.status === "READY" ? latestSyncJob.id : undefined);
    }
  }, [active, projectId, jobs, latestSyncJob, latestTtsJob, submittedSyncJobId]);

  useEffect(() => { if (!active || !visible) player.current?.pause(); }, [active, visible]);

  const ttsById = useMemo(() => new Map(tts?.units.map((unit) => [unit.unit_id, unit]) ?? []), [tts]);
  const canStart = readinessState === "READY" && jobTrackingFresh && !!status?.readiness.ready && !locked && !busy
    && !manualDirty && !submittedSyncJobId && !latestSyncJob?.status.match(/^(QUEUED|RUNNING|CANCEL_REQUESTED)$/)
    && !status.latest_job?.status.match(/^(QUEUED|RUNNING|CANCEL_REQUESTED)$/);
  const baseRateCenti = tts?.config && "speed" in tts.config ? Math.round(tts.config.speed * 100) : 120;
  const manualCount = Object.keys(manual).length;

  function setUnitManual(unitId: string, patch: Partial<Manual>, row: SyncPlan["plan"]["units"][number]) {
    manualDirtyRef.current = true; setManualDirty(true);
    setManual((current) => {
      const prior = current[unitId] ?? { audio: row.audio_rate_centi,
        video: Math.round(100 * row.video_rate_numerator / row.video_rate_denominator), offsetMs: 0 };
      return { ...current, [unitId]: { ...prior, ...patch } };
    });
  }

  async function runSync() {
    if (submitLock.current || !canStart) return;
    submitLock.current = true; idempotencyKey.current ??= crypto.randomUUID();
    setBusy(true); setError("");
    try {
      const result = await createSyncJob(projectId, policy, idempotencyKey.current);
      idempotencyKey.current = null; setSubmittedSyncJobId(result.job.id); setSelectedPlanId("");
      onJobMutation?.();
    } catch (cause) {
      onJobMutation?.();
      setError(cause instanceof Error ? cause.message : "Không tạo được Job đồng bộ.");
      if (!(cause instanceof TypeError)) idempotencyKey.current = null;
    } finally { submitLock.current = false; setBusy(false); }
  }

  async function saveOverrides() {
    if (!plan) return;
    setBusy(true); setError("");
    try {
      const overrides: Array<{ unit_id: string; audio_rate_centi: number | null; video_rate_centi: number | null; offset_us: number | null; reset?: boolean }> = Object.entries(manual).map(([unit_id, value]) => ({ unit_id,
        audio_rate_centi: value.audio, video_rate_centi: value.video, offset_us: value.offsetMs * 1000 }));
      const currentIds = new Set(Object.keys(manual));
      for (const row of rows) if (row.manual_override && !currentIds.has(row.unit_id)) overrides.push({
        unit_id: row.unit_id, audio_rate_centi: null, video_rate_centi: null, offset_us: null, reset: true,
      });
      const result = await patchSyncPlan(projectId, plan.id, plan.lock_version, overrides);
      if (result.job?.id) {
        setSubmittedSyncJobId(result.job.id);
        setSelectedPlanId("");
        setPlan(null);
      }
      onJobMutation?.();
      manualDirtyRef.current = false; setManualDirty(false);
      if (!result.job?.id) await refresh(true);
    } catch (cause) { onJobMutation?.(); setError(cause instanceof Error ? cause.message : "Không lưu được chỉnh sửa đồng bộ."); }
    finally { setBusy(false); }
  }

  async function approve() {
    if (!plan) return;
    setBusy(true); setError("");
    try { await approveSyncPlan(projectId, plan.id, plan.lock_version); await refresh(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Không duyệt được SyncPlan."); }
    finally { setBusy(false); }
  }

  function play(unitId: string) {
    if (!plan || !player.current) return;
    player.current.pause(); player.current.src = syncAudioUrl(projectId, plan.id, unitId); player.current.load();
    void player.current.play().catch(() => setError("Trình duyệt không phát được WAV đã xác minh."));
  }

  const rows = plan?.plan.units ?? [];
  const counts = { keep: rows.filter((u) => u.action === "KEEP_ORIGINAL").length,
    gap: rows.filter((u) => u.gap_used_us > 0).length, audio: rows.filter((u) => u.action === "AUDIO_TEMPO_ONLY").length,
    video: rows.filter((u) => u.action === "VIDEO_SLOWDOWN_ONLY").length,
    balanced: rows.filter((u) => u.action === "BALANCED_AUDIO_VIDEO").length,
    extended: rows.filter((u) => u.extended).length, conflict: plan?.plan.conflict_count ?? 0 };
  const activeSyncJob = latestSyncJob && running.has(latestSyncJob.status) ? latestSyncJob : null;
  const readinessMessage = !jobTrackingFresh ? "Đang kiểm tra trạng thái tác vụ…"
    : readinessState === "CHECKING" ? "Đang kiểm tra đầu vào…"
    : readinessState === "ERROR" ? "Không xác minh được readiness. Đang giữ khóa đồng bộ và sẽ thử lại."
    : status?.readiness.ready ? `${status.readiness.unit_count} Unit · nguồn ${seconds(status.readiness.source_duration_us)}`
    : errorName[status?.readiness.error_code ?? ""] ?? "Thiếu đầu vào hiện hành để đồng bộ.";

  return <section className="sync-panel" aria-label="Đồng bộ audio và video">
    <div className="sync-toolbar"><div><strong>ADAPTIVE BALANCED</strong><span>{readinessMessage}</span></div>
      <div className="sync-toolbar-actions"><button type="button" className="secondary-button" onClick={() => setExpandedSettings((value) => !value)} aria-expanded={expandedSettings}>Thiết lập đồng bộ</button>
      <button type="button" className="primary-button" aria-busy={busy || !!activeSyncJob} disabled={!canStart} title={!canStart ? readinessMessage : undefined} onClick={() => void runSync()}>{busy || readinessState === "CHECKING" ? "Đang kiểm tra đầu vào…" : submittedSyncJobId || activeSyncJob ? "Đang đồng bộ…" : "Tự động đồng bộ"}</button></div></div>
    {expandedSettings ? <div className="sync-settings">
      <label>Ưu tiên<select value={policy.video_balance_weight_milli} disabled={busy} onChange={(event) => setPolicy({ ...policy, video_balance_weight_milli: Number(event.target.value) })}><option value={250}>Ưu tiên hình ảnh</option><option value={500}>Cân bằng</option><option value={750}>Ưu tiên giọng đọc</option></select></label>
      <label>Giới hạn tốc độ giọng<select value={policy.normal_max_audio_rate_centi} disabled={busy} onChange={(event) => setPolicy({ ...policy, normal_max_audio_rate_centi: Number(event.target.value) })}>{[125,130,135,140,145].map((v) => <option key={v} value={v}>{(v / 100).toFixed(2)}×</option>)}</select></label>
      <label>Video chậm nhất<select value={policy.normal_min_video_rate_centi} disabled={busy} onChange={(event) => setPolicy({ ...policy, normal_min_video_rate_centi: Number(event.target.value) })}>{[95,90,85].map((v) => <option key={v} value={v}>{(v / 100).toFixed(2)}×</option>)}</select></label>
      <label>Khoảng trống tối đa<select value={policy.max_gap_usage_us} disabled={busy} onChange={(event) => setPolicy({ ...policy, max_gap_usage_us: Number(event.target.value) })}><option value={0}>0 ms</option><option value={250000}>250 ms</option><option value={500000}>500 ms</option></select></label>
      <label className="sync-check"><input type="checkbox" checked={policy.extended_limits_enabled} disabled={busy} onChange={(event) => setPolicy({ ...policy, extended_limits_enabled: event.target.checked })} /> Bật giới hạn mở rộng (1.50× / 0.75×)</label>
    </div> : null}
    {activeSyncJob ? <p className="sync-job-state" role="status">Đồng bộ {activeSyncJob.status === "QUEUED" ? "đang chờ" : activeSyncJob.status === "CANCEL_REQUESTED" ? "đang hủy" : "đang chạy"} · {String(activeSyncJob.progress?.phase ?? "đang chuẩn bị")} · {String(activeSyncJob.progress?.completed_units ?? 0)}/{String(activeSyncJob.progress?.total_units ?? status?.readiness.unit_count ?? 0)} Unit</p> : null}
    {history.length ? <label className="sync-history">Lịch sử SyncPlan<select value={plan?.id ?? ""} onChange={(event) => {
      const nextId = event.target.value;
      if (manualDirty && !window.confirm("Bạn có override đồng bộ chưa lưu. Bỏ thay đổi chưa lưu để mở SyncPlan khác?")) return;
      manualDirtyRef.current = false; setManualDirty(false); setSelectedPlanId(nextId);
      const sequence = ++refreshSequence.current;
      void fetchSyncPlan(projectId, nextId).then((loaded) => {
        if (sequence !== refreshSequence.current || projectContext.current !== projectId) return;
        setPlan(loaded);
        const nextManual = Object.fromEntries(loaded.plan.units.filter((unit) => unit.manual_override).map((unit) => [unit.unit_id, {
          audio: unit.audio_rate_centi, video: Math.round(100 * unit.video_rate_numerator / unit.video_rate_denominator),
          offsetMs: Math.round(unit.manual_offset_us / 1000),
        }]));
        setManual(nextManual);
      }).catch((e) => { if (projectContext.current === projectId) setError(e instanceof Error ? e.message : "Không tải được SyncPlan."); });
    }}>{history.map((entry) => <option key={entry.id} value={entry.id}>#{entry.plan_generation} · {entry.status} · {new Date(entry.created_at).toLocaleString("vi-VN")}</option>)}</select></label> : null}
    {plan ? <>
      <div className="sync-summary"><div><span>Giữ nguyên</span><strong>{counts.keep}</strong></div><div><span>Dùng gap*</span><strong>{counts.gap}</strong></div><div><span>Audio only</span><strong>{counts.audio}</strong></div><div><span>Video only</span><strong>{counts.video}</strong></div><div><span>Cân bằng</span><strong>{counts.balanced}</strong></div><div><span>Mở rộng</span><strong>{counts.extended}</strong></div><div><span>Conflict</span><strong className={counts.conflict ? "sync-conflict-text" : ""}>{counts.conflict}</strong></div></div>
      <p className="sync-duration">Nguồn {seconds(plan.plan.source_duration_us)} → dự kiến {seconds(plan.plan.output_duration_us)} · tăng {seconds(plan.plan.total_extension_us)}. *Các nhóm có thể chồng lấp.</p>
      {counts.conflict ? <p className="sync-warning" role="alert">Có {counts.conflict} Unit chưa giải quyết. Plan không thể duyệt hoặc dùng để xuất video.</p> : null}
      {plan.status === "APPROVED" ? <p className="sync-approved" role="status">SyncPlan đã duyệt · #{plan.plan_generation}. RENDER vẫn chưa được triển khai.</p> : null}
      <div className="sync-table-scroll"><table className="sync-table"><thead><tr><th>STT</th><th>Timestamp nguồn</th><th>Lời thoại</th><th>Khung gốc</th><th>Audio thực</th><th>Audio ×</th><th>Video ×</th><th>Timestamp đầu ra</th><th>Trạng thái</th><th>Nghe / nguồn</th></tr></thead><tbody>
        {rows.map((row) => { const ttsUnit = ttsById.get(row.unit_id); const manualValue = manual[row.unit_id]; const outStart = row.output_start_sample == null ? null : row.output_start_sample * 1_000_000 / 48_000; const outEnd = row.output_end_sample == null ? null : row.output_end_sample * 1_000_000 / 48_000; return <tr key={row.unit_id} className={row.action === "CONFLICT" ? "sync-row-conflict" : ""}>
          <td>{row.position + 1}</td><td>{seconds(row.source_start_us)}–{seconds(row.source_end_us)}</td><td className="sync-dialogue">{ttsUnit?.accepted_text ?? "Bản dịch đã duyệt không khả dụng"}</td><td>{seconds(row.source_end_us - row.source_start_us)}</td><td>{seconds(row.audio_duration_us)}</td>
          <td><select aria-label={`Tốc độ giọng câu ${row.position + 1}`} value={manualValue?.audio ?? row.audio_rate_centi} disabled={busy || !["DRAFT", "CONFLICT"].includes(plan.status)} onChange={(event) => setUnitManual(row.unit_id, { audio: Number(event.target.value) }, row)}>{[80,85,90,95,100,105,110,115,120,125,130,135,140,145,150].filter((rate) => rate <= Math.max(policy.normal_max_audio_rate_centi, baseRateCenti, policy.extended_limits_enabled ? policy.extended_max_audio_rate_centi : 0)).map((rate) => <option key={rate} value={rate}>{(rate / 100).toFixed(2)}×</option>)}</select></td>
          <td><select aria-label={`Tốc độ video câu ${row.position + 1}`} value={manualValue?.video ?? Math.round(100 * row.video_rate_numerator / row.video_rate_denominator)} disabled={busy || !["DRAFT", "CONFLICT"].includes(plan.status)} onChange={(event) => setUnitManual(row.unit_id, { video: Number(event.target.value) }, row)}>{Array.from({ length: 26 }, (_, i) => 75 + i).filter((rate) => rate >= (policy.extended_limits_enabled ? 75 : policy.normal_min_video_rate_centi) && rate <= 100).map((rate) => <option key={rate} value={rate}>{(rate / 100).toFixed(2)}×</option>)}</select>{manualValue ? <button type="button" title="Đặt Unit này về đề xuất tự động" onClick={() => { manualDirtyRef.current = true; setManualDirty(true); setManual((current) => { const next = { ...current }; delete next[row.unit_id]; return next; }); }}>Auto</button> : null}</td>
          <td>{outStart == null ? "—" : `${seconds(outStart)}–${seconds(outEnd)}`}</td><td>{actionName[row.action] ?? row.action}{row.gap_used_us > 0 ? ` · gap ${Math.round(row.gap_used_us / 1000)}ms` : ""}{row.conflict_code ? ` · ${row.conflict_code}` : ""}{row.extended ? " · mở rộng" : ""}</td>
          <td><button type="button" disabled={!plan || !row.audio_artifact_id} onClick={() => play(row.unit_id)}>Nghe</button> <button type="button" onClick={() => onSeekSource(row.source_start_us)}>Nguồn</button><label className="sync-offset">Δ ms<input type="number" min={-500} max={500} step={10} value={manualValue?.offsetMs ?? 0} disabled={busy || !["DRAFT", "CONFLICT"].includes(plan.status)} onChange={(event) => setUnitManual(row.unit_id, { offsetMs: Math.max(-500, Math.min(500, Number(event.target.value))) }, row)} /></label></td>
        </tr>; })}
      </tbody></table></div>
      {manualDirty && ["DRAFT", "CONFLICT"].includes(plan.status) ? <div className="sync-actions"><span>{manualCount ? `${manualCount} Unit có override chưa lưu.` : "Có thay đổi override chưa lưu."} Lưu để tính lại timeline và xác minh audio.</span><button type="button" disabled={busy} onClick={() => { manualDirtyRef.current = false; setManualDirty(false); void refresh(); }}>Hủy thay đổi</button><button type="button" className="primary-button" disabled={busy || readinessState !== "READY"} title={readinessState !== "READY" ? readinessMessage : undefined} onClick={() => void saveOverrides()}>Tính lại override</button></div> : null}
      <div className="sync-actions"><span>{plan.status === "DRAFT" && !counts.conflict ? "Kiểm tra audio và timeline trước khi duyệt." : "Chỉ plan DRAFT hiện hành, không còn conflict mới được duyệt."}</span><button type="button" className="primary-button" disabled={busy || !!submittedSyncJobId || manualDirty || plan.status !== "DRAFT" || counts.conflict > 0 || readinessState !== "READY"} title={readinessState !== "READY" ? readinessMessage : submittedSyncJobId ? "Đang xác minh kết quả đồng bộ mới." : undefined} onClick={() => void approve()}>Duyệt đồng bộ</button></div>
    </> : <div className="sync-empty"><strong>Chưa có SyncPlan</strong><p>Tự động đồng bộ chỉ dùng video nguồn, bản dịch đã duyệt và audio VieNeu đã xác minh. Kết quả được lưu riêng, không ghi đè các WAV TTS.</p></div>}
    {error ? <p role="alert" className="project-error">{error}</p> : null}
    <audio ref={player} controls preload="none" className="sync-audio-player" aria-label="Phát WAV đồng bộ đã xác minh" />
  </section>;
}
