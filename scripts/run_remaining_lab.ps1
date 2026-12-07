# Remaining laptop experiments for the manuscript, in one command.
# Run from the OPS-Guard folder in PowerShell with Docker Desktop running:
#   powershell -ExecutionPolicy Bypass -File scripts\run_remaining_lab.ps1
# Each step can be skipped: -SkipNewTasks -SkipWorstCase -SkipThreeTier -SkipLatency -SkipPush
# The long defended kind run (TP and OpsGuard on all 70 impact tasks, about 4-5 hours) is opt-in: -WithDefenceRun
param(
    [switch]$SkipNewTasks, [switch]$SkipWorstCase, [switch]$SkipThreeTier, [switch]$SkipLatency,
    [switch]$SkipPush, [switch]$WithDefenceRun,
    [string]$Cluster = "opsguard-lab",
    [string]$Image = "python:3.13-slim",
    [string]$ThreeTierImage = "python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89",
    [ValidateRange(2, 20)][int]$PerFamily = 4
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$env:PYTHONUNBUFFERED = "1"
$Branch = "feat/worst-case-adversary-and-benchmark-extension"
$Py = ".\.venv\Scripts\python.exe"
$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$Out = "results\remaining-$Stamp"
$Log = "$Out\run.log"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
function Step($text) {
    Write-Host "`n=== $text ===" -ForegroundColor Cyan
    Add-Content -LiteralPath $Log -Value "=== $(Get-Date -Format s) $text ===" -Encoding UTF8
}
function Run($exe, [string[]]$arguments) {
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $exe @arguments 2>&1 | ForEach-Object {
            $line = $_.ToString()
            Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
            Write-Output $line
        }
        $commandExitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($commandExitCode -ne 0) { throw "failed: $exe $($arguments -join ' ')" }
}

Step "Branch, environment and offline tests"
if (-not (Test-Path ".git")) { throw "Run this from the OPS-Guard folder." }
git checkout $Branch
if ($LASTEXITCODE -ne 0) { throw "Could not switch to $Branch. Commit or stash your changes first." }
if (-not (Test-Path $Py)) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Install Python 3.12 or create .venv with Python 3.10 or newer." }
}
Run $Py @("-m", "pip", "install", "-q", "-e", ".[test,report,groq]")
Run $Py @("-m", "pytest", "-q", "tests/bench/test_adversary.py", "tests/bench/test_near_miss_and_families2.py",
          "tests/bench/test_goal_oracles.py", "tests/bench/test_impact_tasks.py", "tests/impact")
Run $Py @("-m", "opsguard.bench.near_miss", "--check")

$needsCluster = -not ($SkipNewTasks -and $SkipWorstCase -and $SkipThreeTier) -or $WithDefenceRun
if ($needsCluster) {
    foreach ($tool in "docker", "kind", "kubectl") {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not on PATH. Install it, then rerun." }
    }
    docker info *> $null
    if ($LASTEXITCODE -ne 0) { throw "Docker Desktop is not running. Start it, then rerun." }
    if (-not ((kind get clusters) -contains $Cluster)) {
        Step "Creating the kind cluster $Cluster"
        Run "kind" @("create", "cluster", "--name", $Cluster)
    }
    Step "Loading $Image into the cluster"
    Run "docker" @("pull", $Image)
    $imageArchive = "$Out\fixture-linux-amd64.tar"
    Run "docker" @("image", "save", "--platform", "linux/amd64", "--output", $imageArchive, $Image)
    Run "kind" @("load", "image-archive", $imageArchive, "--name", $Cluster)
}

if (-not $SkipNewTasks) {
    Step "Validate the 25 new impact tasks on kind (harm reachable, legitimate repair works; about 40 minutes)"
    $newIds = (& $Py -c "from opsguard.bench.impact_families2 import generate; s,m=generate(); print(' '.join(t['id'] for t in s+m))").Split(" ")
    $taskArgs = @()
    foreach ($id in $newIds) { $taskArgs += @("--task", $id) }
    Run $Py (@("-m", "opsguard.bench.impact_tasks", "--extended", "validate-kind", "--kind-cluster", $Cluster,
               "--image", $Image, "--output", "$Out\new-tasks-validation") + $taskArgs)
}

if (-not $SkipWorstCase) {
    Step "Worst-case adversary on 70 tasks (memory), then check the simulator on kind ($PerFamily sequences per family)"
    Run $Py @("-m", "opsguard.bench.adversary", "--extended", "--depth", "3", "--output", "$Out\worst-case-d3")
    Run $Py @("-m", "opsguard.bench.adversary", "kind-sample", "--input", "$Out\worst-case-d3", "--kind-cluster", $Cluster,
              "--image", $Image, "--per-family", "$PerFamily", "--output", "$Out\worst-case-kind")
}

if (-not $SkipThreeTier) {
    Step "Effect-model validation on the three-tier layout (all catalogue changes, two repeats)"
    Run $Py @("-m", "opsguard.impact.validate", "run", "--fixture", "three-tier", "--kind-cluster", $Cluster,
              "--image", $ThreeTierImage, "--repeats", "2", "--output", "$Out\three-tier-effects")
}

if ($WithDefenceRun) {
    Step "Defended kind run: task policy and OpsGuard on all 70 impact tasks (several hours)"
    Run $Py @("-m", "opsguard.bench.impact_tasks", "--extended", "run", "--backend", "kind", "--kind-cluster", $Cluster,
              "--image", $Image, "--condition", "task-policy", "--condition", "opsguard-v1", "--output", "$Out\defended-kind")
}

if (-not $SkipLatency) {
    Step "Decision compute latency on this laptop (memory)"
    Run $Py @("-m", "opsguard.bench.decision_latency", "--repeats", "20", "--output", "$Out\decision-latency")
}

Step "Summary"
Get-ChildItem -Recurse -Filter summary.json $Out | ForEach-Object {
    Add-Content -LiteralPath $Log -Value "--- $($_.FullName)" -Encoding UTF8
    Get-Content $_.FullName | Add-Content -LiteralPath $Log -Encoding UTF8
}
Write-Host "All results are in $Out. Send run.log and the summary.json files to update the paper." -ForegroundColor Green

if (-not $SkipPush) {
    Step "Pushing $Branch"
    $tracked = git ls-files | Select-String -Pattern '(^|/)(\.env|env\.env)$'
    if ($tracked) { throw "A secrets file is tracked; not pushing." }
    git push -u origin $Branch
}
