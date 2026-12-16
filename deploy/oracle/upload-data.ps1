# Copy your trade log, prices and settings from this PC to the Oracle server.
#
#   powershell -ExecutionPolicy Bypass -File deploy\oracle\upload-data.ps1 -Server 1.2.3.4 -Key C:\Users\you\.ssh\oracle.key
#
# This REPLACES the data on the server (market.db and config.yaml). Run it once, right after setup.sh.
# Afterwards the server is the one to use; trades logged on this PC later are not copied.
param(
    [Parameter(Mandatory = $true)][string]$Server,
    [Parameter(Mandatory = $true)][string]$Key,
    [string]$User = "ubuntu"
)
$ErrorActionPreference = "Stop"
$root = Resolve-Path "$PSScriptRoot\..\.."
$py = Join-Path $root ".venv\Scripts\python.exe"
$tmp = Join-Path $env:TEMP "tradeagent-upload"
New-Item -ItemType Directory -Force $tmp | Out-Null

# A consistent copy of the database even if the dashboard is open.
& $py -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" `
    (Join-Path $root "data\market.db") (Join-Path $tmp "market.db")
Copy-Item (Join-Path $root "config.yaml") (Join-Path $tmp "config.yaml") -Force

$dest = "${User}@${Server}"
ssh -i $Key $dest "sudo systemctl stop tradeagent.service"
scp -i $Key (Join-Path $tmp "market.db") (Join-Path $tmp "config.yaml") "${dest}:tradeagent-data/"
ssh -i $Key $dest "sudo systemctl start tradeagent.service"
Remove-Item -Recurse -Force $tmp
Write-Host "Uploaded market.db and config.yaml to $Server and restarted the dashboard."
