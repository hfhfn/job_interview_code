<#
.SYNOPSIS
    一键启动三个子项目的教学演示环境。

.DESCRIPTION
    - agent-review   : FastAPI 后端 + 同源前端，http://localhost:8000
    - mcp-auth-demo  : MCP Server，http://127.0.0.1:8100/mcp（另开终端跑 agent.py 演示）
    - deepeval-course: 无常驻服务，按需执行 uv run pytest / uv run python example01.py

    每个子项目使用各自独立的 uv 虚拟环境（各自目录下的 .venv 与 uv.lock）。

.PARAMETER SkipDocker
    跳过 docker compose（复用已启动的 PostgreSQL / Langfuse 等容器）。

.PARAMETER DryRun
    只打印将要执行的命令，不实际启动。

.EXAMPLE
    pwsh scripts/dev.ps1
    pwsh scripts/dev.ps1 -SkipDocker
#>
[CmdletBinding()]
param(
    [switch]$SkipDocker,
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
    Write-Step '启动 agent-review 依赖容器（PostgreSQL/pgvector、Langfuse、MinIO、Redis）'
    $compose = Join-Path $Root 'agent-review/docker-compose.yml'
    if ($DryRun) {
        Write-Host "    docker compose -f $compose up -d" -ForegroundColor DarkGray
    } else {
        & docker compose -f $compose up -d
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

# ---------- 3. 检查 Ollama ----------
Write-Step '检查 Ollama 嵌入模型 bge-m3'
$ollamaOk = $false
try {
    $tags = Invoke-RestMethod -Uri 'http://localhost:11434/api/tags' -TimeoutSec 3
    $ollamaOk = $tags.models.name -match 'bge-m3' | Select-Object -First 1
} catch { }
if (-not $ollamaOk) {
    Write-Warn2 'Ollama 未运行或缺少 bge-m3，agent-review 启动时可能失败。请执行：ollama serve 与 ollama pull bge-m3'
}

# ---------- 4. 启动常驻服务 ----------
Write-Step '启动常驻服务（各开一个终端窗口）'
Start-Window 'agent-review :8000' (Join-Path $Root 'agent-review') 'uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload'
Start-Window 'mcp-auth-demo :8100' (Join-Path $Root 'mcp-auth-demo') 'uv run python mcp_server.py'

# ---------- 5. 输出访问信息 ----------
Write-Step '就绪后的访问方式'
@'
    agent-review 前端/接口 : http://localhost:8000/
    agent-review Swagger   : http://localhost:8000/docs
    Langfuse 控制台        : http://localhost:3000

    MCP 演示（另开终端，保持 Server 运行）：
        cd mcp-auth-demo; uv run python agent.py

    DeepEval 评测（按需执行）：
        cd deepeval-course; uv run pytest
        cd deepeval-course; uv run python example01.py

    停止容器：
        docker compose -f agent-review/docker-compose.yml down
'@ | Write-Host
