<#
.SYNOPSIS
    一键启动三个子项目的教学演示环境。

.DESCRIPTION
    - agent-review   : FastAPI 后端 + 同源前端，http://localhost:18080
    - mcp-auth-demo  : MCP Server，http://127.0.0.1:18100/mcp（另开终端跑 agent.py 演示）
    - deepeval-course: 评测看板 http://127.0.0.1:18200（需先跑评测，或加 -WithDeepEval）

    每个子项目使用各自独立的 uv 虚拟环境（各自目录下的 .venv 与 uv.lock）。

.PARAMETER SkipDocker
    跳过 docker compose（复用已启动的 PostgreSQL 等容器）。

.PARAMETER WithLangfuse
    额外启动 Langfuse 全套（profile: langfuse，需要本地已有镜像）。

.PARAMETER DryRun
    只打印将要执行的命令，不实际启动。

.EXAMPLE
    pwsh scripts/dev.ps1
    pwsh scripts/dev.ps1 -SkipDocker
#>
[CmdletBinding()]
param(
    [switch]$SkipDocker,
    [switch]$WithLangfuse,
    [switch]$WithDeepEval,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

function Write-Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Warn2($msg) { Write-Host "[warn] $msg" -ForegroundColor Yellow }

function Invoke-Cmd {
    param([string]$WorkDir, [string[]]$CmdArgs)
    $cmdline = "uv " + ($CmdArgs -join ' ')
    Write-Host "    ($WorkDir) $cmdline" -ForegroundColor DarkGray
    if ($DryRun) { return }
    Push-Location $WorkDir
    try { & uv @CmdArgs } finally { Pop-Location }
}

function Start-Window {
    param([string]$Title, [string]$WorkDir, [string]$Command)
    Write-Host "    [$Title] $WorkDir > $Command" -ForegroundColor DarkGray
    if ($DryRun) { return }
    Start-Process -FilePath 'pwsh' `
        -ArgumentList '-NoExit', '-Command', "`$host.UI.RawUI.WindowTitle='$Title'; Set-Location '$WorkDir'; $Command" `
        -WorkingDirectory $WorkDir | Out-Null
}

# ---------- 0. 前置检查 ----------
Write-Step '前置检查'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw '未找到 uv，请先安装：https://docs.astral.sh/uv/'
}
Write-Host "    uv: $(uv --version)" -ForegroundColor DarkGray

if (-not $SkipDocker) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Warn2 '未找到 docker，跳过容器启动（agent-review 将无法连接数据库）'
        $SkipDocker = $true
    } elseif (-not (docker info 2>$null)) {
        Write-Warn2 'Docker 引擎未运行，请先打开 Docker Desktop；已跳过容器启动'
        $SkipDocker = $true
    }
}

# ---------- 1. agent-review 依赖服务 ----------
if (-not $SkipDocker) {
    Write-Step '启动 agent-review 依赖容器（PostgreSQL/pgvector）'
    $compose = Join-Path $Root 'agent-review/docker-compose.yml'
    $composeArgs = @('compose', '-f', $compose)
    if ($WithLangfuse) { $composeArgs += @('--profile', 'langfuse') }
    $composeArgs += @('up', '-d')
    if ($DryRun) {
        Write-Host "    docker $($composeArgs -join ' ')" -ForegroundColor DarkGray
    } else {
        & docker @composeArgs
        if ($LASTEXITCODE -ne 0) { throw 'docker compose up 失败' }
        Write-Host '    等待 PostgreSQL 就绪…' -ForegroundColor DarkGray
        for ($i = 0; $i -lt 30; $i++) {
            $healthy = (& docker inspect --format '{{.State.Health.Status}}' agent_postgres 2>$null)
            if ($healthy -eq 'healthy') { break }
            Start-Sleep -Seconds 2
        }
        if ($healthy -ne 'healthy') { Write-Warn2 "PostgreSQL 健康检查未通过（当前：$healthy）" }
    }
} else {
    Write-Step '跳过容器启动'
}

# ---------- 2. 同步各子项目 uv 环境 ----------
Write-Step '同步 uv 环境'
Invoke-Cmd (Join-Path $Root 'agent-review') @('sync')
Invoke-Cmd (Join-Path $Root 'mcp-auth-demo') @('sync')
Invoke-Cmd (Join-Path $Root 'deepeval-course') @('sync')

# ---------- 3. 检查 .env ----------
Write-Step '检查 .env 配置'
$missingEnv = @()
foreach ($proj in @('agent-review', 'deepeval-course')) {
    if (-not (Test-Path (Join-Path $Root "$proj/.env"))) { $missingEnv += $proj }
}
if ($missingEnv.Count -gt 0) {
    Write-Warn2 ("缺少 .env：{0}，请复制对应目录下的 .env.example 并填入密钥" -f ($missingEnv -join ', '))
}

# ---------- 4. 启动常驻服务 ----------
Write-Step '启动常驻服务（各开一个终端窗口）'
Start-Window 'agent-review :18080' (Join-Path $Root 'agent-review') 'uv run uvicorn app.main:app --host 127.0.0.1 --port 18080 --reload'
Start-Window 'mcp-auth-demo :18100' (Join-Path $Root 'mcp-auth-demo') 'uv run python mcp_server.py'

if ($WithDeepEval) {
    Write-Host '    DeepEval 评测会调用模型 API，耗时较长…' -ForegroundColor DarkGray
    Start-Window 'deepeval-dashboard :18200' (Join-Path $Root 'deepeval-course') 'uv run python dashboard.py'
}

# ---------- 5. 输出访问信息 ----------
Write-Step '就绪后的访问方式'
@'
    agent-review 前端/接口 : http://localhost:18080/
    agent-review Swagger   : http://localhost:18080/docs
    Langfuse 控制台        : http://localhost:13000（需 --WithLangfuse）

    MCP 演示页面           : http://127.0.0.1:18100/（身份 / 场景 / 审计日志）
    MCP 命令行演示         : cd mcp-auth-demo; uv run python agent.py

    DeepEval 看板          : http://127.0.0.1:18200/（-WithDeepEval 启动）
    DeepEval 仅跑评测      : cd deepeval-course; uv run python dashboard.py --run-only

    停止容器：
        docker compose -f agent-review/docker-compose.yml down
'@ | Write-Host
