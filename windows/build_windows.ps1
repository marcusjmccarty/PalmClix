# Build PalmClix for Windows (run from the repository root or this folder).
#   powershell -ExecutionPolicy Bypass -File windows\build_windows.ps1
# Produces windows\dist\PalmClix\ (PalmClix.exe, palmclix_backend.exe, _internal\,
# Demo\, LICENSES\ with LICENSES\third-party\, NOTICE.md, README.txt) and
# PalmClix-Windows.zip in the repository root. Every step must pass; the first
# failure stops the build and says which step failed.
#
# The offline demo is a synthetic recording (colour test cards) written by
# tools\make_synthetic_captures.py. A recording of your own is bundled instead
# only if you set PALMCLIX_DEMO_CAPTURE=C:\path\to\capture.pcap yourself
# (never set in CI).
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $Here
Set-Location $Root

$LibusbVersion = "1.0.27"
$Py = "python"
$Dist = "$Here\dist\PalmClix"
$Gui = "$Dist\PalmClix.exe"
$Helper = "$Dist\palmclix_backend.exe"
$Checks = "$Here\build_checks.py"
$Synthetic = "$Here\build\synthetic"
$Snapshots = "$Here\build\snapshots"

function Step([string]$Text) { Write-Host ""; Write-Host "== $Text" }
function Fail([string]$Text) { throw "BUILD FAILED: $Text" }

# Runs a native command, shows its output and, if it fails, puts its last 20 lines in
# the failure message: CI turns that message into an annotation, which everyone can
# read, while the log itself needs a signed-in GitHub account.
function Invoke-Checked([string]$What, [scriptblock]$Command) {
  $ErrorActionPreference = "Continue"     # merged stderr lines never stop the build
  $Tail = [System.Collections.Generic.List[string]]::new()
  $global:LASTEXITCODE = 1                # stays 1 if the command cannot even be started
  & $Command 2>&1 | ForEach-Object {
    $Line = "$_"
    Write-Host $Line
    $Tail.Add($Line)
    if ($Tail.Count -gt 20) { $Tail.RemoveAt(0) }
  }
  if ($global:LASTEXITCODE -ne 0) {
    $Text = $Tail -join "`n"
    if ($Text.Length -gt 3000) { $Text = $Text.Substring($Text.Length - 3000) }
    Fail "$What (exit code $global:LASTEXITCODE):`n$Text"
  }
}

# PalmClix.exe is a windowed program, so '&' would not wait for it: start it and
# wait at most $GuiTimeout seconds. Its hidden flags write their results to files
# and never show a dialog, so a run that does not end is a failure as well (an
# error box nobody can click would otherwise hold the build for hours).
$GuiTimeout = 600
function Invoke-Gui([string]$Arguments) {
  $Process = Start-Process -FilePath $Gui -ArgumentList $Arguments -PassThru
  $null = $Process.Handle   # keeps the exit code readable after the process has ended
  if (-not $Process.WaitForExit($GuiTimeout * 1000)) {
    Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
    Show-CrashLog
    Fail "PalmClix.exe $Arguments did not finish within $GuiTimeout seconds"
  }
  $Process.WaitForExit()
  return $Process.ExitCode
}

function Show-CrashLog {
  $Crash = Join-Path $env:TEMP "PalmClix-crash.log"
  if (Test-Path $Crash) { Get-Content $Crash | ForEach-Object { Write-Host "   $_" } }
}

Step "1/7 Python environment"
if (-not (Test-Path "$Root\.venv-win\Scripts\python.exe")) {
  & $Py -m venv "$Root\.venv-win"
  if ($LASTEXITCODE -ne 0) { Fail "could not create .venv-win with '$Py' (install 64-bit Python 3.12)" }
}
$Venv = "$Root\.venv-win\Scripts\python.exe"
& $Venv -m pip install --upgrade pip | Out-Null
Invoke-Checked "pip install failed" { & $Venv -m pip install -r requirements.txt "pyinstaller>=6,<7" }

Step "2/7 libusb $LibusbVersion"
$Dll = "$Here\libusb-1.0.dll"
if (-not (Test-Path $Dll)) {
  $Archive = "$env:TEMP\libusb-$LibusbVersion.7z"
  Invoke-WebRequest "https://github.com/libusb/libusb/releases/download/v$LibusbVersion/libusb-$LibusbVersion.7z" -OutFile $Archive
  $Out = "$env:TEMP\libusb-$LibusbVersion"
  & 7z x $Archive "-o$Out" -y | Out-Null
  if ($LASTEXITCODE -ne 0) { Fail "could not extract libusb (is 7-Zip installed?)" }
  $Found = Get-ChildItem $Out -Recurse -Filter "libusb-1.0.dll" |
    Where-Object { $_.FullName -match "MS64|x64|MinGW64" -and $_.FullName -match "dll" } |
    Select-Object -First 1
  if (-not $Found) { Fail "64-bit libusb-1.0.dll not found in the libusb archive" }
  Write-Host "   using $($Found.FullName)"
  Copy-Item $Found.FullName $Dll
}

Step "3/7 Icon"
& $Venv -B -c "from PIL import Image; Image.open(r'$Root\Artwork\PalmClix_icon_1024.png').save(r'$Here\PalmClix.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
if ($LASTEXITCODE -ne 0) { Fail "could not write PalmClix.ico" }

Step "4/7 Unit tests"
# tools\run_tests.py runs them like `python -m unittest discover -s tests` and, on
# GitHub Actions, also reports each failing test as an annotation.
& $Venv -B "$Root\tools\run_tests.py"
if ($LASTEXITCODE -ne 0) { Fail "unit tests failed (see the annotations or the log above)" }

Step "5/7 PyInstaller"
Invoke-Checked "PyInstaller failed" {
  & $Venv -m PyInstaller --noconfirm --clean --distpath "$Here\dist" --workpath "$Here\build" "$Here\PalmClix.spec"
}
foreach ($File in @($Gui, $Helper)) { if (-not (Test-Path $File)) { Fail "$File was not built" } }

Step "6/7 Checks of the packaged app"
Write-Host "   palmclix_backend.exe --forensics (public catalog)"
Invoke-Checked "palmclix_backend.exe --forensics failed" {
  & $Helper --forensics "$Root\tests\fixtures\after_power_loss_catalog.bin"
}

Write-Host "   synthetic recordings replayed through palmclix_backend.exe"
if (Test-Path $Synthetic) { Remove-Item $Synthetic -Recurse -Force }
Invoke-Checked "tools\make_synthetic_captures.py failed" { & $Venv -B "$Root\tools\make_synthetic_captures.py" $Synthetic }
$Work = Join-Path $env:TEMP ("palmclix-smoke-" + [guid]::NewGuid())
Invoke-Checked "the packaged helper did not replay the synthetic recordings correctly" {
  & $Venv -B $Checks replay $Synthetic $Work $Helper
}

Write-Host "   PalmClix.exe --self-test (on the replayed demo session)"
$Report = Join-Path $Work "self-test.txt"
$Code = Invoke-Gui "--self-test `"$Report`" --session `"$Work\demo`""
if (Test-Path $Report) { Get-Content $Report | Where-Object { $_ -notmatch "^PASS" } | ForEach-Object { Write-Host "   $_" } }
if ($Code -ne 0) {
  Show-CrashLog
  $Failed = @(if (Test-Path $Report) { Get-Content $Report | Where-Object { $_ -match "^FAIL" } }) -join "; "
  Fail "PalmClix.exe --self-test exited with code $Code $Failed"
}

Write-Host "   PalmClix.exe --dump-luts against decode_palmclix"
$Luts = Join-Path $Work "luts.json"
$Code = Invoke-Gui "--dump-luts `"$Luts`""
if ($Code -ne 0) { Show-CrashLog; Fail "PalmClix.exe --dump-luts exited with code $Code" }
Invoke-Checked "the Image Process tables of PalmClix.exe differ from decode_palmclix" { & $Venv -B $Checks luts $Luts }

Write-Host "   PalmClix.exe --render-snapshots (windows\build\snapshots)"
if (Test-Path $Snapshots) { Remove-Item $Snapshots -Recurse -Force }
$Code = Invoke-Gui "--render-snapshots `"$Snapshots`" --session `"$Work\demo`""
if ($Code -ne 0) { Show-CrashLog; Fail "PalmClix.exe --render-snapshots exited with code $Code" }
Invoke-Checked "the rendered camera window looks wrong" { & $Venv -B $Checks snapshots $Snapshots }

Step "7/7 Demo, licences, README and zip"
$Demo = "$Synthetic\demo.pcap"
if ($env:PALMCLIX_DEMO_CAPTURE) {
  # The owner's opt-in: bundle your own recording as the offline demo.
  $Demo = $env:PALMCLIX_DEMO_CAPTURE
  if (-not (Test-Path $Demo -PathType Leaf)) { Fail "PALMCLIX_DEMO_CAPTURE names a missing file: $Demo" }
  Write-Host "   PALMCLIX_DEMO_CAPTURE is set: bundling $Demo as the offline demo"
  Invoke-Checked "the packaged helper could not replay $Demo" {
    & $Venv -B $Checks replay-one $Demo (Join-Path $Work "opt-in-demo") $Helper
  }
}
New-Item -ItemType Directory -Force "$Dist\Demo" | Out-Null
Copy-Item $Demo "$Dist\Demo\demo_capture.pcap" -Force
foreach ($Name in @("LICENSES", "NOTICE.md")) {
  if (-not (Test-Path "$Root\$Name")) { Fail "$Name is missing; the zip must carry the licence texts and notices" }
  if (Test-Path "$Dist\$Name") { Remove-Item "$Dist\$Name" -Recurse -Force }
  Copy-Item "$Root\$Name" "$Dist\$Name" -Recurse -Force
}
Write-Host "   licence files of the bundled Python, Python packages and PyInstaller (LICENSES\third-party)"
Invoke-Checked "the licence files or notices of the bundled components are incomplete" {
  & $Venv -B $Checks licenses "$Dist\LICENSES\third-party"
}
Copy-Item "$Here\README-Windows.txt" "$Dist\README.txt" -Force
Remove-Item $Work -Recurse -Force -ErrorAction SilentlyContinue
$Zip = "$Root\PalmClix-Windows.zip"
if (Test-Path $Zip) { Remove-Item $Zip }
Compress-Archive -Path $Dist -DestinationPath $Zip
Write-Host "Built $Zip"
