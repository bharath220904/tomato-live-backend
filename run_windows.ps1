$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (!(Test-Path ".venv\Scripts\python.exe")) { py -3.12 -m venv .venv }
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
if (!$env:JWT_SECRET) { $env:JWT_SECRET = (& $python -c "import secrets; print(secrets.token_hex(32))") }
if (!$env:WEBHOOK_SECRET) { $env:WEBHOOK_SECRET = "whsec_aiopen_r2_test" }
if (!$env:ENABLE_EVAL) { $env:ENABLE_EVAL = "true" }
if (!$env:DATABASE_PATH) { $env:DATABASE_PATH = "./data/tomato.db" }
Write-Host "API docs: http://127.0.0.1:8000/docs"
& $python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
