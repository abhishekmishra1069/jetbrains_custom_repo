<#
.SYNOPSIS
    run.ps1 - convenience wrapper around generator.py for local / on-prem use.

.DESCRIPTION
    Usage:
        .\run.ps1 [inputVersion.txt] [AllowedPlugin.xml] [nexus_url] [output.xml]

    All arguments are optional and fall back to sensible defaults / env vars.
    Requires: python, pip (dependencies from requirements.txt)
#>

# 'set -euo pipefail' equivalent in PowerShell
$ErrorActionPreference = "Stop"

# SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" & cd "$SCRIPT_DIR"
$ScriptDir = Split-Path -Path $MyInvocation.MyCommand.Definition -Parent
Set-Location $ScriptDir

# Handle positional arguments with defaults and env var fallbacks
$InputVersion   = if ($args[0]) { $args[0] } else { "sample-input/inputVersion.txt" }
$AllowedPlugins = if ($args[1]) { $args[1] } else { "sample-input/AllowedPlugin.xml" }
$NexusUrl       = if ($args[2]) { $args[2] } else { $env:NEXUS_URL }
$Output         = if ($args[3]) { $args[3] } else { "updatePlugins.xml" }

# Check if NEXUS_URL is empty
if ([string]::IsNullOrWhiteSpace($NexusUrl)) {
    Write-Error "ERROR: NEXUS_URL not provided. Pass it as the 3rd argument or set the NEXUS_URL env var."
    Exit 1
}

# Create virtual environment if it doesn't exist
if (-not (Test-Path -Path ".venv" -PathType Container)) {
    Write-Host "Creating virtual environment (.venv)..."
    python -m venv .venv
}

# Source the virtual environment (Windows uses 'Activate.ps1')
. .venv\Scripts\Activate.ps1

Write-Host "Installing dependencies..."
pip install --quiet -r requirements.txt

Write-Host "Running generator..."
# Note: Using python instead of python3 as 'python' is standard on Windows
python generator.py `
  --input-version "$InputVersion" `
  --allowed-plugins "$AllowedPlugins" `
  --nexus-url "$NexusUrl" `
  --output "$Output"

Write-Host "Done. Output written to: $Output"