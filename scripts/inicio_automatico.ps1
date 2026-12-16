param(
    [switch]$Remover
)

# Liga (ou, com -Remover, desliga) a abertura do assistente ao entrar no Windows:
# um atalho na pasta Inicializar que roda scripts\iniciar_fundo.py com o pythonw.exe
# do .venv (servidor oculto + janela flutuante, sem janela de terminal).

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Startup = [Environment]::GetFolderPath("Startup")
$Atalho = Join-Path $Startup "Assistente Pessoal.lnk"

if ($Remover) {
    if (Test-Path $Atalho) {
        Remove-Item $Atalho
        Write-Host "Inicio automatico desligado." -ForegroundColor Yellow
    } else {
        Write-Host "O inicio automatico ja estava desligado."
    }
    exit 0
}

$Pythonw = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    throw "Nao achei $Pythonw. Rode o rodar.bat uma vez para criar o .venv."
}

$Shell = New-Object -ComObject WScript.Shell
$Link = $Shell.CreateShortcut($Atalho)
$Link.TargetPath = $Pythonw
$Link.Arguments = '"' + (Join-Path $ProjectDir "scripts\iniciar_fundo.py") + '"'
$Link.WorkingDirectory = $ProjectDir
$Link.Description = "Assistente Pessoal: servidor e janela flutuante"
$Link.Save()
Write-Host "Inicio automatico ligado: $Atalho" -ForegroundColor Green
Write-Host "Para desligar: .\scripts\inicio_automatico.ps1 -Remover"
