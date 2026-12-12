# Install agentleash with the best tool available: uv, then pipx, then pip --user.
# Never needs administrator rights and prints each command before running it.
#
#   irm https://raw.githubusercontent.com/rkeshri04/agentleash/main/install.ps1 | iex
#
# Environment:
#   AGENTLEASH_VERSION   install this release instead of the latest (for example 1.2.0)
#   AGENTLEASH_METHOD    force one of: uv, pipx, pip
#   AGENTLEASH_DRY_RUN   set to 1 to print the command without running it
#   AGENTLEASH_PACKAGE   install this requirement or wheel instead of agentleash-cli (for testing)
#
# Exit code 0 when installed, 1 on any failure. A failure throws rather than calling
# exit, so piping this into iex never closes the user's shell.

$ErrorActionPreference = 'Stop'

function Stop-Install([string]$Message) {
    throw "agentleash install: $Message"
}

function Test-Command([string]$Name) {
    [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

if ($env:AGENTLEASH_PACKAGE) { $package = $env:AGENTLEASH_PACKAGE }
elseif ($env:AGENTLEASH_VERSION) { $package = "agentleash-cli==$($env:AGENTLEASH_VERSION)" }
else { $package = 'agentleash-cli' }

# The first Python that is 3.10+, which is what the package requires.
function Find-Python {
    $probe = 'import sys; sys.exit(sys.version_info < (3, 10))'
    foreach ($candidate in @(@('python'), @('python3'), @('py', '-3'))) {
        if (-not (Test-Command $candidate[0])) { continue }
        $rest = @($candidate | Select-Object -Skip 1)
        # Windows PowerShell 5.1 turns redirected native stderr into a terminating error.
        try { & $candidate[0] @rest -c $probe 2>$null } catch { continue }
        if ($LASTEXITCODE -eq 0) { return , $candidate }
    }
    return $null
}

$python = Find-Python

$method = $env:AGENTLEASH_METHOD
if (-not $method) {
    if (Test-Command 'uv') { $method = 'uv' }
    elseif (Test-Command 'pipx') { $method = 'pipx' }
    elseif ($python) { $method = 'pip' }
}

if (-not $method) {
    Stop-Install "found none of uv, pipx or Python 3.10+.`nInstall one, then run this again:`n  uv:     https://docs.astral.sh/uv/getting-started/installation/`n  Python: https://www.python.org/downloads/"
}
switch ($method) {
    'uv' { if (-not (Test-Command 'uv')) { Stop-Install 'uv is not installed' } }
    'pipx' { if (-not (Test-Command 'pipx')) { Stop-Install 'pipx is not installed' } }
    'pip' { if (-not $python) { Stop-Install 'Python 3.10 or newer is not installed' } }
    default { Stop-Install "AGENTLEASH_METHOD must be uv, pipx or pip, not '$method'" }
}

switch ($method) {
    'uv' { $command = @('uv', 'tool', 'install', '--force', $package) }
    'pipx' { $command = @('pipx', 'install', '--force', $package) }
    'pip' { $command = @($python) + @('-m', 'pip', 'install', '--user', '--upgrade', $package) }
}

Write-Host "Installing with ${method}:"
Write-Host "  $($command -join ' ')"
if ($env:AGENTLEASH_DRY_RUN -eq '1') {
    Write-Host 'Dry run: nothing was installed.'
    return
}

$rest = @($command | Select-Object -Skip 1)
& $command[0] @rest
if ($LASTEXITCODE -ne 0) {
    Stop-Install 'the install command failed. Try another method with $env:AGENTLEASH_METHOD = "uv", "pipx" or "pip".'
}

# Where the chosen tool puts the command, in case it is not on PATH yet.
if ($method -eq 'pip') {
    $pyRest = @($python | Select-Object -Skip 1)
    $binDir = (& $python[0] @pyRest -c 'import sysconfig; print(sysconfig.get_path("scripts", "nt_user"))').Trim()
}
elseif ($method -eq 'uv' -and $env:UV_TOOL_BIN_DIR) { $binDir = $env:UV_TOOL_BIN_DIR }
elseif ($method -eq 'pipx' -and $env:PIPX_BIN_DIR) { $binDir = $env:PIPX_BIN_DIR }
else { $binDir = Join-Path $HOME '.local\bin' }

$onPath = Test-Command 'agentleash'
$exe = Join-Path $binDir 'agentleash.exe'
if ($onPath) { $run = 'agentleash' }
elseif (Test-Path $exe) { $run = $exe }
else { Stop-Install "installed, but the agentleash command was not found in $binDir" }

& $run --version
if ($LASTEXITCODE -ne 0) { Stop-Install "installed, but '$run --version' failed" }

if (-not $onPath) {
    Write-Host ''
    Write-Host "$binDir is not on your PATH, so your shell cannot find agentleash yet."
    switch ($method) {
        'uv' { Write-Host 'Fix it with: uv tool update-shell' }
        'pipx' { Write-Host 'Fix it with: pipx ensurepath' }
        default { Write-Host "Add $binDir to your user PATH." }
    }
    Write-Host 'Then open a new terminal.'
}

Write-Host ''
Write-Host 'Next: cd into a git repository and run: agentleash init'
