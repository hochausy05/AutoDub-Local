$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$requestText = [Console]::In.ReadToEnd()
$request = ConvertFrom-Json -InputObject $requestText
if ([string]::IsNullOrWhiteSpace($request.nonce) -or $request.purpose -notin @('source', 'relink', 'preflight', 'render_output') -or (($request.purpose -notin @('preflight')) -and [string]::IsNullOrWhiteSpace($request.project_id)) -or ($request.purpose -eq 'relink' -and [string]::IsNullOrWhiteSpace($request.asset_id))) {
    exit 2
}
if ([System.Threading.Thread]::CurrentThread.GetApartmentState() -ne [System.Threading.ApartmentState]::STA) {
    throw 'picker_requires_sta'
}
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class AutoDubPickerNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);
  [DllImport("user32.dll", SetLastError=true)] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int x, int y, int cx, int cy, uint flags);
}
'@

function New-AutoDubPickerOwner {
    $owner = [System.Windows.Forms.Form]::new()
    $owner.Text = 'AutoDub - Chọn vị trí lưu'
    $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen
    $owner.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::FixedToolWindow
    $owner.ShowInTaskbar = $false
    $owner.TopMost = $true
    $owner.Width = 280
    $owner.Height = 74
    $owner.MinimizeBox = $false
    $owner.MaximizeBox = $false
    $owner.ControlBox = $false
    $label = [System.Windows.Forms.Label]::new()
    $label.Text = 'Đang mở cửa sổ chọn thư mục của AutoDub…'
    $label.AutoSize = $true
    $label.Left = 12
    $label.Top = 12
    $owner.Controls.Add($label)
    return $owner
}

function Activate-AutoDubPickerOwner([System.Windows.Forms.Form] $owner) {
    $owner.Show()
    $owner.Activate()
    $handle = $owner.Handle
    [void][AutoDubPickerNative]::ShowWindowAsync($handle, 5)
    [void][AutoDubPickerNative]::SetWindowPos($handle, [IntPtr](-1), 0, 0, 0, 0, 0x0001 -bor 0x0002)
    [void][AutoDubPickerNative]::BringWindowToTop($handle)
    $activated = [AutoDubPickerNative]::SetForegroundWindow($handle)
    if (-not $activated) {
        $foreground = [AutoDubPickerNative]::GetForegroundWindow()
        [uint32]$foregroundPid = 0
        $foregroundThread = [AutoDubPickerNative]::GetWindowThreadProcessId($foreground, [ref]$foregroundPid)
        $currentThread = [AutoDubPickerNative]::GetCurrentThreadId()
        $attached = $false
        if ($foregroundThread -ne 0 -and $foregroundThread -ne $currentThread) {
            $attached = [AutoDubPickerNative]::AttachThreadInput($currentThread, $foregroundThread, $true)
        }
        try {
            [void][AutoDubPickerNative]::BringWindowToTop($handle)
            $activated = [AutoDubPickerNative]::SetForegroundWindow($handle)
        } finally {
            if ($attached) { [void][AutoDubPickerNative]::AttachThreadInput($currentThread, $foregroundThread, $false) }
        }
    }
    if (-not $activated) { throw 'picker_foreground_denied' }
}

if ($request.purpose -eq 'render_output') {
    $owner = New-AutoDubPickerOwner
    $dialog = [System.Windows.Forms.FolderBrowserDialog]::new()
    $dialog.Description = 'Chọn thư mục lưu video AutoDub'
    $dialog.ShowNewFolderButton = $true
    try {
        Activate-AutoDubPickerOwner $owner
        $result = $dialog.ShowDialog($owner)
        $payload = if ($result -eq [System.Windows.Forms.DialogResult]::OK) {
            @{ nonce = $request.nonce; cancelled = $false; path = $dialog.SelectedPath }
        } else {
            @{ nonce = $request.nonce; cancelled = $true }
        }
        [Console]::Out.Write((ConvertTo-Json -InputObject $payload -Compress))
    } finally {
        $dialog.Dispose()
        $owner.Dispose()
    }
    exit 0
}
$owner = New-AutoDubPickerOwner
$dialog = [System.Windows.Forms.OpenFileDialog]::new()
$dialog.Title = if ($request.purpose -eq 'relink') { 'Chọn lại video nguồn' } else { 'Chọn video nguồn' }
$dialog.Filter = 'Video files|*.mp4;*.mkv;*.mov;*.avi;*.webm;*.m4v;*.mpeg;*.mpg;*.ts;*.wmv|All files|*.*'
$dialog.Multiselect = $false
try {
    Activate-AutoDubPickerOwner $owner
    $result = $dialog.ShowDialog($owner)
    $payload = if ($result -eq [System.Windows.Forms.DialogResult]::OK) {
        @{ nonce = $request.nonce; cancelled = $false; path = $dialog.FileName }
    } else {
        @{ nonce = $request.nonce; cancelled = $true }
    }
    [Console]::Out.Write((ConvertTo-Json -InputObject $payload -Compress))
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
