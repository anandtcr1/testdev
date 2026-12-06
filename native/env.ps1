# Loads the settings for a native (non-Docker) run into the current PowerShell session.
# Usage, from the project folder, in every new PowerShell window:
#     . .\native\env.ps1
# (note the leading dot and space: it keeps the variables in this window)
# Reads ..\.env, then native.env (which overrides it). {ROOT} = the project folder, ${NAME} = a
# value already loaded.

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path -replace '\\', '/'

function Import-EnvFile([string]$Path) {
    foreach ($line in Get-Content -LiteralPath $Path) {
        $t = $line.Trim()
        if ($t -eq "" -or $t.StartsWith("#")) { continue }
        $i = $t.IndexOf("=")
        if ($i -lt 1) { continue }
        $name = $t.Substring(0, $i).Trim()
        $value = $t.Substring($i + 1).Trim()
        if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $value = $value.Replace("{ROOT}", $Root)
        $value = [regex]::Replace($value, '\$\{(\w+)\}', { param($m) [Environment]::GetEnvironmentVariable($m.Groups[1].Value) })
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
    }
}

Import-EnvFile (Join-Path $Root ".env")
Import-EnvFile (Join-Path $PSScriptRoot "native.env")
New-Item -ItemType Directory -Force -Path (Join-Path $Root "data") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Root "watch") | Out-Null

# Tesseract OCR (its installer does not add itself to PATH)
$tesseract = Join-Path $env:ProgramFiles "Tesseract-OCR"
if ($env:ProgramFiles -and (Test-Path (Join-Path $tesseract "tesseract.exe")) -and -not ($env:Path -split ";" -contains $tesseract)) {
    $env:Path = "$tesseract;$env:Path"
}

# The project's virtual environment, if it exists (created in RUN-NATIVE-WINDOWS.md step 3)
$activate = Join-Path $Root "backend\.venv\Scripts\Activate.ps1"
if (Test-Path $activate) { . $activate }

Write-Host "Native settings loaded. Project folder: $Root"
Write-Host "Database: $env:DATABASE_URL"
