param(
    [string]$BotToken
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$envPath = Join-Path $root ".env"

docker --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "未找到 Docker，请先安装 Docker Desktop 或 Docker Engine。"
}
docker compose version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "未找到 docker compose，请先安装 Docker Compose v2 插件。"
}

if (-not (Test-Path $envPath)) {
    Copy-Item ".env.example" ".env"
    Write-Host "已根据 .env.example 创建 .env。"
}

New-Item -ItemType Directory -Force -Path (Join-Path $root "cookie-inbox") | Out-Null

function Read-SecretLine {
    param([string]$Prompt)
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}
function Read-EnvValue {
    param([string]$Name)
    $line = Select-String -Path $envPath -Pattern "^$([regex]::Escape($Name))=" | Select-Object -First 1
    if ($null -eq $line) { return "" }
    return ($line.Line -replace "^[^=]*=", "")
}

function Set-EnvValue {
    param([string]$Name, [string]$Value)
    $lines = @(Get-Content -Path $envPath -Encoding UTF8)
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^$([regex]::Escape($Name))=") {
            $lines[$i] = "$Name=$Value"
            $found = $true
            break
        }
    }
    if (-not $found) {
        $lines += "$Name=$Value"
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($envPath, $lines, $utf8NoBom)
}

$token = Read-EnvValue "TELEGRAM_BOT_TOKEN"
if ([string]::IsNullOrWhiteSpace($token)) {
    if ([string]::IsNullOrWhiteSpace($BotToken)) {
        $BotToken = Read-SecretLine "请输入 Telegram Bot Token"
    }
    if ([string]::IsNullOrWhiteSpace($BotToken)) {
        throw "Bot Token 不能为空。"
    }
    Set-EnvValue "TELEGRAM_BOT_TOKEN" $BotToken
}

$apiKey = Read-EnvValue "MUSE2API_KEY"
if ([string]::IsNullOrWhiteSpace($apiKey)) {
    $bytes = New-Object byte[] 24
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $apiKey = "m2a_" + (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
    Set-EnvValue "MUSE2API_KEY" $apiKey
    Write-Host "已生成 MUSE2API_KEY 并写入 .env（不会显示在终端）。"
}

if ([string]::IsNullOrWhiteSpace((Read-EnvValue "ALLOWED_USER_IDS"))) {
    Write-Host "提示：ALLOWED_USER_IDS 为空，任何人都可以使用机器人，且无法使用 Cookie 导入。建议先给 Bot 发 /id 获取自己的数字 ID 后填入 .env。"
}

docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
    throw "docker compose 启动失败，请检查上方日志。"
}

$port = Read-EnvValue "MUSE2API_HOST_PORT"
if ([string]::IsNullOrWhiteSpace($port)) { $port = "18610" }
Write-Host ""
Write-Host "启动完成。管理面板：http://127.0.0.1:$port/admin"
Write-Host "把导出的 Muse Cookie .txt/.json 放入 $(Join-Path $root 'cookie-inbox')，Bot 会自动导入；也可以私聊发送给 Bot。"
Write-Host "使用 /cookies 查看 Cookie 导入状态，使用 docker compose logs -f tg-bot 查看机器人日志。"
