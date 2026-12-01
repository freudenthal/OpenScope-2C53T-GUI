<#
.SYNOPSIS
  Make the Windows release package of OpenScope GUI (stage-220, stage-343).

.DESCRIPTION
  One command. Windows PowerShell 5.1. -Version is required. Steps:
   1. Both repositories (this GUI repo and the OpenScope-2C53T product repo next
      to it) must have no changes and no untracked files.
   2. The version in pyproject.toml and openscope_gui/__init__.py must be
      -Version. If not, the script writes -Version into both files and stops
      (exit 3): commit the two files, then run again.
   3. Finds the firmware image: images\guest-coldtrace-<product short HEAD>.bin
      (git rev-parse --short), else the one guest-coldtrace-<first 7 hex>*.bin
      without "-dirty" in the name. -Image overrides.
   4. Output folders: an existing package of this version stops the build.
      -Force removes it only when its build_info.json names the GUI HEAD as
      gui_commit (the same code); a package of other code is never removed.
   5. Exports HEAD of both repositories (git archive), installs the two
      packages from the export into the build venv (no download, no deps),
      then runs pip check in the build venv.
   6. Checks the firmware image (manifest, check_image(), product HEAD, no
      "-dirty" name) and the build dependency commits.
   7. PyInstaller, one-folder, windowed, from packaging/openscope-gui.spec.
   8. Adds firmware\ (image, manifest, SOURCE.txt), LICENSE.txt,
      THIRD-PARTY-NOTICES.txt, README.txt and build_info.json.
   9. Writes <workspace>\releases\openscope-gui-<version>\ (the package folder)
      and <workspace>\releases\openscope-gui-<version>-upload\ with the zip and
      SHA256SUMS.txt.
  The releases folder is in no repository. Never add the zip or the image to a
  repository.

  -DryRun runs steps 1-4 without writing anything (no stamp, no folder, no pip,
  no PyInstaller), prints each check and the resolved values, and exits 0 when
  every check passes, else 4 with the list of failed checks.

  Exit codes: 0 done, 1 build error, 2 no -Version, 3 version stamped,
  4 dry run found problems.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1 -Version <N.N.N> -DryRun
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1 -Version <N.N.N>
#>
[CmdletBinding()]
param(
    [string]$Version = "",          # required, N.N.N
    [string]$Image = "",            # default: <workspace>\images\guest-coldtrace-<product short HEAD>.bin
    [string]$Workspace = "",        # default: the folder that holds this repository
    [string]$BuildVenv = "",        # default: <workspace>\venvs\openscope-build
    [switch]$Force,                 # remove an earlier package of the same version and the same GUI commit
    [switch]$DryRun                 # checks only; writes nothing
)

$ErrorActionPreference = "Stop"
$t0 = Get-Date
$Problems = New-Object System.Collections.Generic.List[string]

function Stop-Build([string]$msg, [int]$code = 1) {
    Write-Host "ERROR: $msg" -ForegroundColor Red
    exit $code
}

# A failed check: stops a real build; a dry run lists it and goes on.
function Fail-Check([string]$msg, [int]$code = 1) {
    if ($DryRun) {
        Write-Host "FAIL      $msg" -ForegroundColor Red
        $Problems.Add($msg)
    } else {
        Stop-Build $msg $code
    }
}

function Invoke-Git([string]$repo, [string[]]$gitArgs) {
    $out = & git -C $repo @gitArgs
    if ($LASTEXITCODE -ne 0) { Stop-Build "git -C $repo $($gitArgs -join ' ') failed" }
    return $out
}

function Invoke-Step([string]$what, [string]$exe, [string[]]$exeArgs) {
    & $exe @exeArgs
    if ($LASTEXITCODE -ne 0) { Stop-Build "$what failed (exit $LASTEXITCODE)" }
}

if (-not $Version) {
    Stop-Build "-Version is required (N.N.N, the version of this release), for example: -Version 1.2.3 -DryRun" 2
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { Stop-Build "-Version '$Version' is not N.N.N" 2 }
if ($DryRun) { Write-Host "DRY RUN: checks only, nothing is written" }

# --- paths -------------------------------------------------------------------
$Gui = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $Workspace) { $Workspace = (Resolve-Path (Join-Path $Gui "..")).Path }
$Product = Join-Path $Workspace "OpenScope-2C53T"
if (-not $BuildVenv) { $BuildVenv = Join-Path $Workspace "venvs\openscope-build" }
$Py = Join-Path $BuildVenv "Scripts\python.exe"
$Releases = Join-Path $Workspace "releases"
if (-not (Test-Path $Product)) { Stop-Build "not found: $Product" }
$HavePy = Test-Path $Py
if (-not $HavePy) { Fail-Check "not found: $Py (build venv)" }

$Name = "openscope-gui-$Version"
$Package = Join-Path $Releases $Name
$Upload = Join-Path $Releases "$Name-upload"
$Stage = Join-Path $Releases "_build-$Version"
$Zip = Join-Path $Upload "$Name-win64.zip"
$Sums = Join-Path $Upload "SHA256SUMS.txt"

# --- 1. clean trees ------------------------------------------------------------
$treesOk = $true
foreach ($repo in @($Gui, $Product)) {
    $dirty = Invoke-Git $repo @("status", "--porcelain")
    if ($dirty) {
        $treesOk = $false
        Fail-Check "trees: $repo has changes or untracked files:`n$($dirty -join "`n")"
    }
}
if ($treesOk) { Write-Host "trees     clean (GUI and product)" }

# --- 2. version ----------------------------------------------------------------
$tools = Join-Path $Gui "packaging\release_tools.py"
if ($HavePy) {
    $vers = (& $Py -I $tools versions $Gui)
    if ($LASTEXITCODE -ne 0) { Stop-Build "cannot read the versions" }
    $vers = "$vers".Trim().Split(" ")
    if ($vers[0] -ne $Version -or $vers[1] -ne $Version) {
        if ($DryRun) {
            Fail-Check "would stamp $Version (pyproject.toml / __init__.py say $($vers -join ' / '))"
        } else {
            Invoke-Step "version stamp" $Py @("-I", $tools, "stamp", $Gui, $Version)
            Stop-Build "version stamped to $Version (was $($vers -join ' / ')). Commit pyproject.toml and openscope_gui/__init__.py, then run again." 3
        }
    } else {
        Write-Host "version   $Version"
    }
}

# --- heads and tags ------------------------------------------------------------
$GuiCommit = "$(Invoke-Git $Gui @('rev-parse', 'HEAD'))".Trim()
$ProductCommit = "$(Invoke-Git $Product @('rev-parse', 'HEAD'))".Trim()
$ProductShort = "$(Invoke-Git $Product @('rev-parse', '--short', 'HEAD'))".Trim()
$GuiTag = "$(& git -C $Gui tag --points-at HEAD)".Trim()
$ProductTag = "$(& git -C $Product tag --points-at HEAD)".Trim()
Write-Host "GUI       $GuiCommit $GuiTag"
Write-Host "product   $ProductCommit $ProductTag"

# --- 3. firmware image -----------------------------------------------------------
$Images = Join-Path $Workspace "images"
if ($Image) {
    Write-Host "image     $Image (-Image)"
    if (Test-Path $Image) { $Image = (Resolve-Path $Image).Path }
    else { Fail-Check "firmware image not found: $Image" }
} else {
    $Image = Join-Path $Images "guest-coldtrace-$ProductShort.bin"
    Write-Host "image     $Image"
    if (-not (Test-Path $Image)) {
        $pattern = "guest-coldtrace-" + $ProductCommit.Substring(0, 7) + "*.bin"
        $found = @()
        if (Test-Path $Images) {
            $found = @(Get-ChildItem -Path $Images -Filter $pattern -File | Where-Object { $_.Name -notmatch '-dirty' })
        }
        if ($found.Count -eq 1) {
            $Image = $found[0].FullName
            Write-Host "image     $Image (the one match of $pattern)"
        } else {
            $list = ($found | ForEach-Object { $_.Name }) -join ", "
            if (-not $list) { $list = "none" }
            Fail-Check "firmware image not found: $Image; matches of $pattern without -dirty: $list (build it with build.sh guest-coldtrace, then openscope manifest)"
        }
    }
}

# --- 4. output folders -----------------------------------------------------------
Write-Host "package   $Package"
Write-Host "upload    $Upload"
$foldersOk = $true
$existing = @(@($Package, $Upload) | Where-Object { Test-Path $_ })
if ($existing.Count -gt 0) {
    if (-not $Force) {
        $foldersOk = $false
        Fail-Check "$($existing -join ', ') exists. Use -Force to make this version again (same GUI commit only)."
    } else {
        $info = Join-Path $Package "build_info.json"
        $old = ""
        try { $old = "$((Get-Content -Raw $info | ConvertFrom-Json).gui_commit)" } catch { $old = "" }
        if (-not $old) {
            $foldersOk = $false
            Fail-Check "-Force refused: cannot read gui_commit from $info, so $Name may hold a released package of other code"
        } elseif ($old -ne $GuiCommit) {
            $foldersOk = $false
            Fail-Check "-Force refused: $Name was built from GUI $old, not GUI HEAD $GuiCommit (a released package of other code is never removed)"
        } else {
            Write-Host "folders   -Force: $Name is from GUI HEAD, it will be made again"
        }
    }
}
if ($foldersOk -and $existing.Count -eq 0) { Write-Host "folders   free" }

if ($DryRun) {
    Write-Host ""
    Write-Host "resolved  version $Version; GUI $Gui; product $Product"
    Write-Host "          build venv $BuildVenv; releases $Releases"
    Write-Host "          image $Image"
    Write-Host "not run   version stamp, folders, export, pip install, pip check, firmware and dependency checks, PyInstaller, zip"
    if ($Problems.Count -gt 0) {
        Write-Host "DRY RUN: $($Problems.Count) problem(s):" -ForegroundColor Red
        foreach ($p in $Problems) { Write-Host "  - $p" }
        exit 4
    }
    Write-Host "DRY RUN: every check passed"
    exit 0
}

New-Item -ItemType Directory -Force $Releases | Out-Null
foreach ($d in @($Package, $Upload, $Stage)) {
    if (Test-Path $d) { Remove-Item -Recurse -Force $d }
}
New-Item -ItemType Directory $Stage | Out-Null

# --- 5. export and install -----------------------------------------------------
$Exp = Join-Path $Stage "src"
New-Item -ItemType Directory $Exp | Out-Null
$guiTar = Join-Path $Stage "gui.tar"
$libTar = Join-Path $Stage "lib.tar"
Invoke-Git $Gui @("archive", "--format=tar", "--prefix=gui/", "-o", $guiTar, "HEAD") | Out-Null
Invoke-Git $Product @("archive", "--format=tar", "--prefix=product/", "-o", $libTar, "HEAD", "tools/openscope_host") | Out-Null
Invoke-Step "tar (GUI)" "tar.exe" @("-xf", $guiTar, "-C", $Exp)
Invoke-Step "tar (library)" "tar.exe" @("-xf", $libTar, "-C", $Exp)
$ExpGui = Join-Path $Exp "gui"
$ExpLib = Join-Path $Exp "product\tools\openscope_host"
Invoke-Step "pip install" $Py @("-m", "pip", "install", "--quiet", "--no-deps", "--no-index",
    "--no-build-isolation", "--force-reinstall", $ExpLib, $ExpGui)
Invoke-Step "pip check (build venv dependencies, for example the openscope>= pin)" $Py @("-I", "-m", "pip", "check")
$installed = (& $Py -I -c "import openscope, openscope_gui; print(openscope.__version__, openscope_gui.__version__, openscope_gui.__file__)")
if ($LASTEXITCODE -ne 0) { Stop-Build "the installed packages do not import" }
Write-Host "installed openscope / openscope_gui: $installed"
if ("$installed".Split(" ")[1] -ne $Version) { Stop-Build "installed openscope_gui is not $Version" }
if ("$installed" -match [regex]::Escape($Gui)) { Stop-Build "openscope_gui imports from the repository (editable install), not from the build venv" }

# --- 6. firmware and dependencies --------------------------------------------
$expTools = Join-Path $ExpGui "packaging\release_tools.py"
Invoke-Step "firmware check" $Py @("-I", $expTools, "precheck", "--image", $Image, "--product-head", $ProductCommit)
Invoke-Step "dependency check" $Py @("-I", $expTools, "deps", $Product)

# --- 7. PyInstaller ------------------------------------------------------------
$tb = Get-Date
Invoke-Step "PyInstaller" $Py @("-I", "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
    "--distpath", (Join-Path $Stage "dist"), "--workpath", (Join-Path $Stage "work"),
    (Join-Path $ExpGui "packaging\openscope-gui.spec"))
$pyiSecs = [math]::Round(((Get-Date) - $tb).TotalSeconds, 1)
Move-Item (Join-Path $Stage "dist\openscope-gui") $Package

# --- 8. package contents -------------------------------------------------------
Invoke-Step "assemble" $Py @("-I", $expTools, "assemble", "--gui", $ExpGui, "--product", $Product,
    "--image", $Image, "--out", $Package, "--version", $Version, "--gui-commit", $GuiCommit,
    "--product-commit", $ProductCommit, "--gui-tag", $GuiTag, "--product-tag", $ProductTag)

# --- 9. zip and sums -----------------------------------------------------------
New-Item -ItemType Directory $Upload | Out-Null
Invoke-Step "zip" $Py @("-I", $expTools, "zip", $Package, $Zip, $Sums)
Remove-Item -Recurse -Force $Stage

$files = Get-ChildItem -Recurse -File $Package
$size = ($files | Measure-Object -Property Length -Sum).Sum
$zipSize = (Get-Item $Zip).Length
$secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
Write-Host ""
Write-Host "package   $Package"
Write-Host ("          {0} files, {1:N0} B ({2:N1} MB)" -f $files.Count, $size, ($size / 1MB))
Write-Host ("zip       {0}  {1:N0} B ({2:N1} MB)" -f $Zip, $zipSize, ($zipSize / 1MB))
Write-Host "sums      $Sums"
Get-Content $Sums | ForEach-Object { Write-Host "          $_" }
Write-Host "time      $secs s (PyInstaller $pyiSecs s)"
if (-not $GuiTag -or -not $ProductTag) {
    Write-Host "NOTE: a commit has no tag. SOURCE.txt says '(no tag)' for it."
}
Write-Host "Before you publish: push both commits (and tags), or the URLs in SOURCE.txt do not resolve."
exit 0
