param(
    [ValidateSet("local", "iphone", "flutuante", "")]
    [string]$Modo = ""
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$ReqFile = Join-Path $ProjectDir "requirements.txt"
$EnvExample = Join-Path $ProjectDir ".env.example"
$EnvFile = Join-Path $ProjectDir ".env"
$Cloudflared = Join-Path $ProjectDir "tools\cloudflared.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/3] Criando ambiente virtual isolado (.venv)..." -ForegroundColor Cyan
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv .venv --python 3.14
        & uv pip install --python $VenvPython --only-binary :all: -r $ReqFile
    } else {
        & python -m venv .venv
        & $VenvPython -m pip install -r $ReqFile
    }
}

if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item $EnvExample $EnvFile
    Write-Host "[Config] Arquivo .env criado a partir de .env.example." -ForegroundColor Yellow
}

# Garante um APP_PIN de 6 dígitos no .env caso esteja vazio
if (Test-Path $EnvFile) {
    $envLines = Get-Content $EnvFile -Encoding UTF8
    $pinLine = $envLines | Where-Object { $_ -match "^APP_PIN=" } | Select-Object -First 1
    $currentPin = ""
    if ($pinLine) {
        $currentPin = ($pinLine -replace "^APP_PIN=", "").Trim()
    }
    if (-not $currentPin) {
        $newPin = "{0:D6}" -f (Get-Random -Minimum 100000 -Maximum 999999)
        if ($pinLine) {
            $envLines = $envLines | ForEach-Object {
                if ($_ -match "^APP_PIN=") { "APP_PIN=$newPin" } else { $_ }
            }
        } else {
            $envLines += "APP_PIN=$newPin"
        }
        Set-Content -Path $EnvFile -Value $envLines -Encoding UTF8
        $currentPin = $newPin
        Write-Host "[Seguranca] PIN de acesso gerado no .env: $currentPin" -ForegroundColor Green
    }
}

# Lê HOST, PORT e APP_PIN do .env
$AppHost = "127.0.0.1"
$AppPort = 8000
$AppPin = ""
if (Test-Path $EnvFile) {
    foreach ($line in (Get-Content $EnvFile -Encoding UTF8)) {
        if ($line -match "^HOST=(.+)$") { $AppHost = $Matches[1].Trim() }
        if ($line -match "^PORT=(\d+)$") { $AppPort = [int]$Matches[1].Trim() }
        if ($line -match "^APP_PIN=(.+)$") { $AppPin = $Matches[1].Trim() }
    }
}

if (-not $Modo) {
    Write-Host ""
    Write-Host "=== Assistente Pessoal ===" -ForegroundColor Cyan
    Write-Host "1) Apenas no PC (http://${AppHost}:${AppPort})"
    Write-Host "2) PC + iPhone via HTTPS (Cloudflare Tunnel + QR Code)"
    Write-Host "3) PC + Janela Flutuante no Windows (Avatares + Voz Sintetica)"
    $choice = Read-Host "Escolha [1, 2 ou 3, padrao=1]"
    if ($choice -eq "2") { $Modo = "iphone" }
    elseif ($choice -eq "3") { $Modo = "flutuante" }
    else { $Modo = "local" }
}

if ($Modo -eq "local") {
    Write-Host ""
    Write-Host "Servidor iniciando em http://${AppHost}:${AppPort}" -ForegroundColor Green
    Write-Host "Pressione Ctrl+C para encerrar." -ForegroundColor DarkGray
    & $VenvPython -m uvicorn app.main:get_uvicorn_app --factory --host $AppHost --port $AppPort
    exit $LASTEXITCODE
}

if ($Modo -eq "flutuante") {
    $alreadyUp = $false
    try {
        $probe = Invoke-RestMethod -Uri "http://${AppHost}:${AppPort}/api/health" -TimeoutSec 1
        if ($probe.status -eq "ok") { $alreadyUp = $true }
    } catch {}

    $uvicornLocalProc = $null
    try {
        if (-not $alreadyUp) {
            Write-Host "[1/2] Iniciando servidor local em http://${AppHost}:${AppPort}..." -ForegroundColor Cyan
            $uvicornLocalProc = Start-Process -FilePath $VenvPython `
                -ArgumentList "-m", "uvicorn", "app.main:get_uvicorn_app", "--factory", "--host", $AppHost, "--port", "$AppPort" `
                -WorkingDirectory $ProjectDir `
                -NoNewWindow `
                -PassThru

            $ready = $false
            for ($i = 0; $i -lt 30; $i++) {
                Start-Sleep -Milliseconds 300
                try {
                    $resp = Invoke-RestMethod -Uri "http://${AppHost}:${AppPort}/api/health" -TimeoutSec 2
                    if ($resp.status -eq "ok") { $ready = $true; break }
                } catch {}
            }
            if (-not $ready) {
                throw "Servidor local nao respondeu em http://${AppHost}:${AppPort}/api/health"
            }
        }
        Write-Host "[2/2] Abrindo janela flutuante com avatares selecionaveis..." -ForegroundColor Green
        & $VenvPython -m app.desktop_widget --url "http://${AppHost}:${AppPort}" --token "$AppPin"
    } finally {
        if ($uvicornLocalProc -and -not $uvicornLocalProc.HasExited) {
            Stop-Process -Id $uvicornLocalProc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    exit 0
}

if (-not (Test-Path $Cloudflared)) {
    Write-Host "cloudflared.exe nao encontrado em tools\cloudflared.exe." -ForegroundColor Red
    Write-Host "Baixe com: curl.exe -L -o tools\cloudflared.exe https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
    exit 1
}

$DataDir = Join-Path $ProjectDir "data"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$CfOutLog = Join-Path $DataDir "cloudflared-out.log"
$CfErrLog = Join-Path $DataDir "cloudflared-err.log"
Remove-Item $CfOutLog, $CfErrLog -ErrorAction SilentlyContinue

$uvicornProc = $null
$cfProc = $null

try {
    Write-Host "[1/2] Iniciando servidor local na porta $AppPort..." -ForegroundColor Cyan
    $uvicornProc = Start-Process -FilePath $VenvPython `
        -ArgumentList "-m", "uvicorn", "app.main:get_uvicorn_app", "--factory", "--host", $AppHost, "--port", "$AppPort" `
        -WorkingDirectory $ProjectDir `
        -NoNewWindow `
        -PassThru

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 300
        try {
            $resp = Invoke-RestMethod -Uri "http://${AppHost}:${AppPort}/api/health" -TimeoutSec 2
            if ($resp.status -eq "ok") { $ready = $true; break }
        } catch {}
    }
    if (-not $ready) {
        throw "Servidor local nao respondeu em http://${AppHost}:${AppPort}/api/health"
    }

    Write-Host "[2/2] Abrindo tunel HTTPS para iPhone (cloudflared)..." -ForegroundColor Cyan
    $cfProc = Start-Process -FilePath $Cloudflared `
        -ArgumentList "tunnel", "--url", "http://${AppHost}:${AppPort}", "--no-autoupdate" `
        -WorkingDirectory $ProjectDir `
        -RedirectStandardOutput $CfOutLog `
        -RedirectStandardError $CfErrLog `
        -NoNewWindow `
        -PassThru

    $publicUrl = ""
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        $combined = ""
        if (Test-Path $CfErrLog) { $combined += (Get-Content $CfErrLog -Raw -ErrorAction SilentlyContinue) }
        if (Test-Path $CfOutLog) { $combined += (Get-Content $CfOutLog -Raw -ErrorAction SilentlyContinue) }
        if ($combined -match "https://[a-zA-Z0-9-]+\.trycloudflare\.com") {
            $publicUrl = $Matches[0]
            break
        }
    }

    if (-not $publicUrl) {
        throw "Nao foi possivel obter a URL HTTPS do cloudflared. Verifique data\cloudflared-err.log."
    }

    Write-Host ""
    Write-Host "=================================================" -ForegroundColor Green
    Write-Host "  PC (Local):   http://${AppHost}:${AppPort}" -ForegroundColor White
    Write-Host "  iPhone HTTPS: $publicUrl" -ForegroundColor Green
    Write-Host "  PIN de acesso: $AppPin" -ForegroundColor Yellow
    Write-Host "=================================================" -ForegroundColor Green
    Write-Host ""
    & $VenvPython (Join-Path $ProjectDir "scripts\qr_helper.py") $publicUrl
    Write-Host ""
    Write-Host "No iPhone Safari: abra a URL acima, toque em Compartilhar -> Adicionar a Tela de Inicio." -ForegroundColor Cyan
    Write-Host "Mantenha esta janela aberta. Pressione Ctrl+C para encerrar tudo." -ForegroundColor DarkGray

    while (-not $uvicornProc.HasExited -and -not $cfProc.HasExited) {
        Start-Sleep -Seconds 1
    }
} finally {
    if ($cfProc -and -not $cfProc.HasExited) {
        Stop-Process -Id $cfProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($uvicornProc -and -not $uvicornProc.HasExited) {
        Stop-Process -Id $uvicornProc.Id -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Servidor e tunel encerrados." -ForegroundColor DarkGray
}
