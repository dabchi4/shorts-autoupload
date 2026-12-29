# Автозапуск для Планировщика Windows: заливает на YouTube до -Count роликов канала по одному,
# с паузой -PauseMin..-PauseMax минут между ними (не флудить). Время публикации — из «Публикация:»
# в info.txt или по slots канала. Сам поднимает ShardBrowser, если он закрыт.
# Пример: pwsh -NoProfile -File tools\autorun_youtube.ps1 -Channel chuvachok -Count 8
param(
    [Parameter(Mandatory = $true)][string]$Channel,   # секция channels.ini или её ASCII-псевдоним ниже
    [int]$Count = 8,
    [int]$PauseMin = 6,
    [int]$PauseMax = 10,
    [string]$Profile = "Main"
)
# Планировщик плохо передаёт кириллицу в аргументах — ASCII-псевдонимы секций
$aliases = @{ "chuvachok" = "чувачёк"; "ryzhiy" = "рыжий"; "dashka" = "дашка"; "pawpaw" = "pawpaw"; "vibecode" = "vibecode" }
if ($aliases.ContainsKey($Channel)) { $Channel = $aliases[$Channel] }

$OutputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
Set-Location (Split-Path $PSScriptRoot -Parent)
$log = Join-Path (Get-Location) "autorun.log"
$utf8 = New-Object Text.UTF8Encoding $false
# с повторами: если лог открыт другим процессом (tail и т.п.), Add-Content молча теряет строки
function Write-Log([string]$s) {
    for ($i = 0; $i -lt 20; $i++) {
        try { [IO.File]::AppendAllText($log, "$s`r`n", $utf8); return } catch { Start-Sleep -Milliseconds 300 }
    }
}

function Ensure-Shard {
    foreach ($i in 1..60) {
        try { Invoke-WebRequest http://127.0.0.1:40325/profiles -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true }
        catch { if ($_.Exception.Response) { return $true } }   # 401 без токена — API живо
        if ($i -eq 1 -and -not (Get-Process | Where-Object Name -match 'shard')) {
            Start-Process "$env:LOCALAPPDATA\ShardBrowser Launcher\shardbrowser-launcher.exe"
        }
        Start-Sleep 3
    }
    return $false
}

Write-Log ""
Write-Log "===== автозапуск YouTube $(Get-Date -Format 'dd.MM.yyyy HH:mm') $Channel до $Count"
for ($k = 1; $k -le $Count; $k++) {
    if (-not (Ensure-Shard)) { Write-Log "  ✖ ShardBrowser не отвечает — стоп"; exit 1 }
    $out = & .venv\Scripts\python.exe run.py --profile $Profile --channel $Channel --limit 1 2>&1 | ForEach-Object { "$_" }
    $out | Where-Object { $_ -match '▶|✔|✖|ПРОПУСК|Нечего|недоступн|реклам' } | ForEach-Object { Write-Log "  $_" }
    if ($out -match 'Нечего заливать') { Write-Log "  очередь пуста"; break }
    if (-not ($out -match '✔')) { Write-Log "  ✖ ролик не залит — стоп до следующего запуска"; exit 1 }
    if ($k -lt $Count) { $m = Get-Random -Minimum $PauseMin -Maximum ($PauseMax + 1); Start-Sleep -Seconds ($m * 60) }
}
Write-Log "===== готово $(Get-Date -Format 'HH:mm')"
