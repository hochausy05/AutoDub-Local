# 06 — UX, Editors & User-Configurable Pipeline

> **Phase rule:** `14_SCOPE_BASELINE.md` defines mandatory MVP vs V1/V2 scope; advanced designs in this document do not imply MVP implementation.

## UI-02 desktop workspace implementation (2026-12-12)

The current local UI uses a dark desktop shell with a Project Home and four project hubs: transcript/translation, narration plus the SYNC-01 numeric plan surface, a visibly unimplemented RENDER surface, and persisted Job history. Project creation checks a video through the trusted local picker and FFprobe before creating Project/import records. Job history reads persisted Jobs and Attempts; event rows are derived only from stored lifecycle timestamps and contain no transcript or process output. The selected processing source and existing revision editors remain project-scoped.

Prototype reference: `D:\AutoDub_UIUX_Prototype.html`. The interactive prototype could not be operated in the browser because the computer-use host was unavailable and Brave control was refused. Its source layout and handlers were inspected; its simulated records/actions are not used in production. UI screenshot review at 1366×768 and 1920×1080 is still blocked and must be performed by Technical Review. UI-02D remains open until visual screenshots/manual checks are available.

## MVP-QA-04 pipeline workflow stabilization (2026-12-14)

Media import, ASR, Local Translation, TTS, SYNC and RENDER consume shared Project Job snapshots from App's single sequential poller. Stage mutations request an immediate refresh; terminal TTS completion revalidates SYNC readiness, and terminal SYNC completion loads the Plan with the matching producer Job ID. Sync requests are locked until Job state is fresh, manual draft edits cannot be overwritten by an older response, and approval is disabled while a manual-recalculation Job is active. The backend keeps an approved Plan through transient/unknown dependency reads and marks it stale only after a confirmed identity change.

Hub 01 renders transcript and translation rows in one table. Duplicate legacy segment lists and the second translation table were removed from production JSX. The obsolete light prototype CSS was removed; the remaining production theme is a single dark token root with explicit button variants. Hub 03 shows the encoder used by the finished render and the recorded fallback reason rather than a hardcoded CPU profile. These source and build changes are not browser visual acceptance: browser host and native pipe are unavailable, so 1366×768 and 1920×1080 screenshots and manual Hub navigation remain **NOT RUN/BLOCKED**. See `docs/MVP-QA-04_IMPLEMENTATION_REPORT.md`.

## MVP-QA-04 Hub 01/02 desktop correction (2026-12-14)

Hub 01 places stage status, workflow actions and one paired transcript/translation version selector above one scrollable table. The current active ASR Run is selected without exposing historical Runs in the main workflow. Translation cells are joined only to the exact approved transcript lineage and source Segment mapping; unavailable matches remain blank. Run actions, review/edit/save/cancel and real progress are kept in the compact toolbar. The source player, filename and media metadata live in the left column.

Hub 02 uses persisted TTS and SYNC subtabs. Both components remain mounted and consume the shared Project Job snapshots while hidden; hidden audio playback pauses. The existing TTS defaults remain Hải Đăng, 1.20× and Batch Size 16. Engine readiness is passive and no longer has a manual probe button. SYNC settings and automatic action are grouped together. Table scroll regions are bounded by workspace height. These changes have source-contract and production-build checks, but are **not visual acceptance**: screenshots and manual review at 1366×768 and 1920×1080 are **NOT RUN/BLOCKED** while the CUA browser host is unavailable. See `docs/MVP-QA-04_UI_CORRECTION_REPORT.md`.

**Design principle:** User controls each stage with sensible defaults, explicit advanced options and feedback. Never require a full end-to-end run to inspect an intermediate result.

## 1. Navigation

- **Project Library:** create, import multiple files, search, tag, sort by status/modified date, disk usage, open/rename/delete (V1: backup/restore).
- **Project Workspace:** top source video player and metadata; left stage navigation `Nguồn video`, `Nhận diện`, `Dịch`, `Giọng đọc`, `Đồng bộ`, `Render`, `Nhật ký`.
- **Settings:** data root, export default, AI/network credentials, hardware profile, cache limits, codecs/voices diagnostics (V1: full backup tools).
- **Queue:** active Jobs, retry/cancel, resources, elapsed/time estimates only when grounded.

## 2. Stage layout contract

Every stage has three areas:

1. Configuration panel (simple controls + Advanced drawer with per-project overrides and Save Preset).
2. Primary working area (player/editor/**simple sync table**/preview, seek linked across panels (V2: multitrack timeline)).
3. Status and history pane (`Not started`, `Running`, `Needs review`, `Ready`, `Stale`, `Failed`) with Job attempts and actionable errors.

Buttons: `Chạy`, `Hủy`, `Chạy lại`, `Lưu nháp`, `Duyệt kết quả`, `Bước tiếp`. Disabled actions explain why. Edits do not vanish when switching tabs.

## 3. Source/import

- Offer `Chọn video`, `Sao chép vào Project` (default) or `Dùng file tại vị trí gốc`; `Chọn thư mục lưu trữ Project`; `Chọn thư mục xuất MP4`.
- Show estimated copy time only when based on measured throughput; show progress in bytes. Browser file picker cannot expose an arbitrary trusted full path; Windows-native file/folder dialog via local backend bridge may be needed for true no-copy mode.
- Display ffprobe results, orientation, VFR, embedded audio tracks and thumbnail; allow relink on missing file.

## 4. ASR editor

- Player with current Segment highlighted; click Segment -> seek; double-click text -> edit with timestamp view; split/merge constrained by positive durations.
- Config: source language, model, device/compute, beam, VAD, optional vocabulary, quality preset.
- Show uncertainty flags; user can run recognition again as a **new Run** without deleting corrected transcript.
- Transcript review uses one bounded, scrollable workspace with `Bản gốc` (immutable and read-only) and `Bản đã duyệt` tabs. Show only the latest accepted revision for the active ASR Run; a draft is explicitly labeled and is never presented as accepted. Editing, save, cancel and accept stay in this workspace; acceptance switches to the approved tab.

## 5. Translation review (current MVP)

- Show source text, final Vietnamese and timestamps in one Unit table; clicking a timestamp seeks the selected video. A Pass 1 view is available only for legacy Two-Pass Runs.
- Show Local Translation readiness and real Job progress. Historical Runs retain their recorded provider and model.

## 5.1. Translation editor (TRANS-01B implementation slice)

- The current editor uses two tabs: immutable provider output (`Bản dịch gốc`) and the current accepted revision (`Bản đã duyệt`); an unapproved editable draft is explicitly labelled. If no accepted revision exists, the approved tab offers the source output for approval.
- Rows show source text, final Vietnamese, and timing. A dedicated timestamp button seeks playback; editing text does not seek. Multiple rows save with one `Lưu tất cả` request and optimistic `lock_version`; edits are transactional and all-or-nothing.
- Accepting a draft creates an immutable revision. Re-editing creates/updates a separate draft; prior accepted revisions and provider output remain unchanged. The UI warns before discarding unsaved changes or changing Project/source/run context.
- Pass 1/Pass 2 columns, glossary, undo, line regeneration and fit controls are not part of this implementation slice. The active VieNeu TTS workflow consumes only the accepted current revision; SYNC-01 does not modify that contract.

## 6. TTS editor and player

The approved-translation tab shows VieNeu cache/CUDA readiness, preset voices, speed 0.80–1.50× in 0.05 steps, and batch size 1–16. AutoDub saves settings with the Project when it submits a Job. Controls lock while synthesis is active.

Preview and Unit playback use the same effective WAV processing. A single player streams verified audio. Counts come from Unit state. Use cancel during work and retry failed or interrupted Jobs where eligible. The Run selector provides historical audio when model readiness or preset loading fails. Stale results are labeled as history.

## 7. AV sync workspace — MVP numeric Adaptive Sync table

Under ADR-006, Hub 02 replaces the SYNC placeholder with a reviewable numeric table: source/output timestamps, selected measured WAV duration and absolute audio rate, local video rate, bounded gap use, action/conflict, audio playback and source seek via inverse TimeMap. Controls use Balanced default, opt-in extended limits, settings disclosure and explicit approval. No Hub 5, waveform lane, drag/drop or rendered-MP4 preview. Approval is disabled for stale inputs or unresolved conflict; activity uses actual durable Job state.

- Per-Unit numeric table: original start/end, measured audio duration, allowed gap/offset, proposed placement, overlap/overflow and conflict reason.
- Allowed: edit text and regenerate, bounded WAV tempo adjustment, small shift into empty gap, manual numeric placement. Never automatically change original video duration.
- Clicking a Unit seeks video through the inverse TimeMap; conflicts remain visible. The implementation records the approved-plan/API flow, but browser visual and interaction checks remain BLOCKED pending Technical Review.
- **V2 only:** multitrack drag/drop UI, waveform lanes and advanced retime curves/keyframes. Bounded per-Unit slowdown is in MVP under ADR-006.

## 8. Render workspace (strong user customization)

- Live preview range, choose `[start, end]`, resolution (source, 720p, 1080p, custom), crop/fit/letterbox/rotation/flip, fps preserve vs CFR, codec/encoder, quality, preset.
- Audio: original volume %/mute/ducking, Vietnamese voice level, fade and clipping guard; show peak/loudness and permit preview.
- Subtitles: Off/SRT/ASS/hardcoded; font, size, color, outline, background, line spacing, safe margins, Y position, optional OCR suggestion.
- Video filters are ordinary editorial choices; no misleading "anti-copyright" mode. User must hold rights to sources they edit.
- Output location/name visible before render; render creates new version, not overwrite prior verified file.
- Job monitor shows encoder path, actual FPS, elapsed, estimated remaining only if calculable from measured progress, warnings and open-output action.

## 9. Batch mode — V1, deferred from MVP

- Each video is a separate Project with a preset snapshot. Select profiles for multiple Projects, queue stages; isolate failure and resource locks.
- Operator can pause Queue or cancel individual Job. Prior successful Projects continue; failed Project remains inspectable.

## 10. Accessibility and responsive behavior

- Keyboard navigation, visible focus, screen-reader labels, no color-only error meanings; actionable tooltips.
- Desktop-first UX with 1440/1920/2560 width, smaller windows functional; avoid hiding destructive actions in ambiguous icons.
- Progress events use stable identifiers and don't reset edit drafts during polling.

## 11. Example task scenarios

**Correct translation only:** Open Project -> Translation -> change 2 lines -> Save All -> TTS shows 2 stale Units -> regenerate selected -> Sync recalculates -> short preview -> new render output.

**Change only subtitles:** Open existing Project -> Render -> change ASS style -> Preview 10s -> Render. No ASR, Gemini or TTS rerun.

**Change output folder:** Settings -> choose destination -> export existing verified MP4 without re-encoding.
