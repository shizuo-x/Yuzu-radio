<#
.SYNOPSIS
  One-command deploy for the Yuzu radio bot — replaces the old
  "PuTTY-copy folder + docker compose up" flow.

.DESCRIPTION
  1. Runs the full test gate locally (fails fast — nothing is pushed on red).
  2. Pushes the current branch to the production server's repo over SSH
     (git transport — real history, no folder copying, no line-ending drift).
     The server has receive.denyCurrentBranch=updateInstead, so the push
     updates the checked-out deploy branch's working tree in place.
  3. Rebuilds + restarts the container on the server.
  4. Verifies the boot from live logs and prints a rollback line.

.EXAMPLE
  .\scripts\deploy.ps1                 # gate + push + rebuild + verify
  .\scripts\deploy.ps1 -SkipBuild      # push only (no container restart)
  .\scripts\deploy.ps1 -SkipGate       # push + rebuild, skip tests (emergencies)
#>
param(
    [string]$Branch       = "main",
    [string]$DeployBranch = "revamp-prod",
    [string]$Server       = "rock@192.168.1.3",
    [string]$ServerRepo   = "/home/rock/Yuzu-radio",
    [switch]$SkipGate,
    [switch]$SkipBuild,
    [switch]$AllowDirty
)

$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot   # repo root = parent of scripts/
Set-Location $Repo
$PushUrl = "ssh://$Server$ServerRepo"

# --- 0/4 DIRTY TREE GUARD -------------------------------------------------
# Deploys copy COMMITS. Uncommitted edits are silently left behind, which is
# exactly how the confessions rework sat on disk for weeks while prod kept the
# old behaviour. Refuse to deploy a dirty tree unless explicitly allowed.
if (-not $AllowDirty) {
    $dirty = @(git status --porcelain)
    if ($dirty.Count -gt 0) {
        Write-Host "REFUSING: working tree is not clean - these edits would NOT deploy:" -ForegroundColor Red
        $dirty | ForEach-Object { Write-Host "  $_" -ForegroundColor Red }
        Write-Host "`nCommit them first, or pass -AllowDirty to deploy commits only." -ForegroundColor Yellow
        exit 1
    }
}

Write-Host "== 1/4 GATE ==" -ForegroundColor Cyan
if ($SkipGate) {
    Write-Host "skipped (-SkipGate)" -ForegroundColor Yellow
} else {
    $failed = $false
    foreach ($t in "test_stations.py", "test_playback_state.py", "test_ai_tool_loop.py", "test_station_browser.py", "test_player_extras.py", "test_youtube.py", "test_ytcache.py", "test_panel.py", "test_ui.py") {
        python "tests\$t" | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Host "FAIL  $t" -ForegroundColor Red; $failed = $true }
        else                     { Write-Host "ok    $t" -ForegroundColor Green }
    }
    if ($failed) { Write-Host "`nGate red - nothing was pushed." -ForegroundColor Red; exit 1 }
    python -m py_compile core/stations.py cogs/playback.py cogs/utility.py cogs/panel.py cogs/ai_assistant.py config.py
    if ($LASTEXITCODE -ne 0) { Write-Host "py_compile FAILED" -ForegroundColor Red; exit 1 }
}

Write-Host "`n== 2/4 PUSH (local $Branch -> $DeployBranch on server) ==" -ForegroundColor Cyan
# Remember what the server is running now, so the rollback hint is real.
$prevSha = ((git ls-remote $PushUrl "refs/heads/$DeployBranch") -split "\s+")[0]
git push $PushUrl "${Branch}:refs/heads/$DeployBranch"
if ($LASTEXITCODE -ne 0) { Write-Host "push failed." -ForegroundColor Red; exit 1 }

# Prove the server actually received this commit (never assume a push landed).
$localSha = (git rev-parse HEAD).Trim()
$remoteSha = ((git ls-remote $PushUrl "refs/heads/$DeployBranch") -split "\s+")[0]
if ($remoteSha -ne $localSha) {
    Write-Host "MISMATCH: HEAD is $localSha but the server has $remoteSha" -ForegroundColor Red
    exit 1
}
Write-Host "server has $($localSha.Substring(0,7)) (matches HEAD)" -ForegroundColor Green

if ($SkipBuild) {
    Write-Host "`nPushed. -SkipBuild given: container NOT restarted." -ForegroundColor Yellow
    exit 0
}

Write-Host "`n== 3/4 REBUILD + RESTART on server ==" -ForegroundColor Cyan
# Build and recreate as TWO steps on purpose: `up -d --build` plans the run with the
# image id that exists BEFORE the build, so it regularly builds a new image and then
# leaves the stale container "Running" (silent no-op deploy). Build first, then
# `up -d` sees the new image id and actually recreates.
ssh -o BatchMode=yes $Server "cd $ServerRepo && docker compose build 2>&1 | tail -3"
if ($LASTEXITCODE -ne 0) { Write-Host "build failed." -ForegroundColor Red; exit 1 }

ssh -o BatchMode=yes $Server "cd $ServerRepo && docker compose up -d 2>&1 | tail -3"
if ($LASTEXITCODE -ne 0) { Write-Host "compose up failed." -ForegroundColor Red; exit 1 }
Start-Sleep -Seconds 20

Write-Host "`n== 4/4 VERIFY (image + live boot logs) ==" -ForegroundColor Cyan

# Prove the RUNNING container is the image we just built, not a stale one.
$builtId = (ssh -o BatchMode=yes $Server "docker images yuzu-radio-yuzu --format '{{.ID}}'").Trim()
$runId   = (ssh -o BatchMode=yes $Server "docker inspect yuzu-discord-bot --format '{{.Image}}'").Trim()
Write-Host "built image : $builtId"
Write-Host "running     : $runId"
if (-not $builtId -or $runId -notlike "*$builtId*") {
    Write-Host "STALE CONTAINER: the running container is not the freshly built image." -ForegroundColor Red
    exit 1
}

$verify = ssh -o BatchMode=yes $Server "cd $ServerRepo && docker ps --filter name=yuzu-discord-bot --format '{{.Status}}' && docker logs --since 3m yuzu-discord-bot 2>&1 | grep -E 'PocketBase|Loaded [0-9]+ cogs|Logged in|Synced|ERROR|Traceback' | tail -10"
$verify

$ok = ($verify -match "Logged in") -and -not ($verify -match "Traceback")
if ($ok) {
    $sha = git rev-parse --short HEAD
    Write-Host "`nDEPLOY OK  ($Branch @ $sha -> $DeployBranch)" -ForegroundColor Green
    if ($prevSha) {
        Write-Host "Rollback:  ssh $Server `"cd $ServerRepo && git checkout $($prevSha.Substring(0,7)) && docker compose build && docker compose up -d`""
    }
} else {
    Write-Host "`nVERIFY FAILED - inspect logs: ssh $Server `"docker logs yuzu-discord-bot --tail 100`"" -ForegroundColor Red
    exit 1
}
