# Machina native Windows installer (PowerShell 5.1+).
#
# One command (no WSL):
#   irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex
#
# Optional environment overrides:
#   $env:MACHINA_INSTALL_DIR = "C:\Users\me\machina"
#   $env:MACHINA_NO_UI = "1"
#   $env:MACHINA_DEV = "1"
#   $env:MACHINA_SKIP_INIT = "1"
#
# Requires Git for Windows, Python 3.11+ (with venv), and Node.js 22.19+ for
# the terminal UI. PostgreSQL+pgvector or Docker Desktop is required for the
# database; if Docker Desktop is missing the installer tries winget, then
# starts it and provisions the container automatically. The installer never
# uses a shell string to execute user input.

$ErrorActionPreference = "Stop"
$RepoUrl = if ($env:REPO_URL) { $env:REPO_URL } else { "https://github.com/kiazh/Machina-Harness.git" }
$RepoRef = if ($env:MACHINA_INSTALL_REF) { $env:MACHINA_INSTALL_REF } else { "main" }
$InstallDir = if ($env:MACHINA_INSTALL_DIR) { $env:MACHINA_INSTALL_DIR } else { Join-Path (Get-Location) "machina" }
$NoUI = ($env:MACHINA_NO_UI -eq "1")
$Dev = ($env:MACHINA_DEV -eq "1")
$SkipInit = ($env:MACHINA_SKIP_INIT -eq "1")
$PackageInstall = ($env:MACHINA_PACKAGE_INSTALL -eq "1")
$DefaultDb = "postgresql://postgres:postgres@127.0.0.1:5432/machina"

function Write-Step($Message) { Write-Host "  -  $Message" }
function Write-Warn($Message) { Write-Host "[warn] $Message" -ForegroundColor Yellow }
function Fail($Message) { Write-Host "[error] $Message" -ForegroundColor Red; throw $Message }

function Get-GitHead($AppDir) {
    # npm/Bun installs extract a release archive with no .git directory. A
    # native git failure is a terminating NativeCommandError under
    # $ErrorActionPreference = "Stop" in Windows PowerShell 5.1, so guard it.
    if (-not (Test-Path (Join-Path $AppDir ".git"))) { return "" }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        return (& git -C $AppDir rev-parse HEAD 2>$null | Select-Object -First 1)
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Write-Stage($Title) {
    Write-Host ""
    if ($Host.UI.SupportsVirtualTerminal -and -not [Console]::IsOutputRedirected -and -not (Test-Path Env:NO_COLOR)) {
        $esc = [char]27
        Write-Host "  ${esc}[38;2;170;178;255m|${esc}[0m  $Title"
    } else {
        Write-Host "  $Title"
    }
}

function Write-Banner {
    if (-not $PackageInstall) {
        Write-Stage "MACHINA  Setup"
    }
}

function Sync-Checkout($AppDir) {
    if (-not (Test-Path (Join-Path $AppDir ".git"))) { return }
    # Branch checkouts keep the historical pull behavior. A detached
    # tag-pinned installer clone has no origin/main and `git pull` is a no-op,
    # so re-runs must fetch and check out the requested tag explicitly.
    $dirty = (& git -C $AppDir status --porcelain 2>$null)
    if ($dirty) {
        Write-Warn "Checkout has local changes; leaving it on the current revision."
        return
    }
    $branch = (& git -C $AppDir symbolic-ref --quiet --short HEAD 2>$null)
    if ($branch -and -not $env:MACHINA_INSTALL_REF) {
        & git -C $AppDir pull --ff-only --quiet 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Warn "Could not update the checkout (offline or local changes); using files on disk." }
        return
    }
    $tagRef = "refs/tags/$RepoRef"
    $detached = $true
    & git -C $AppDir fetch --depth 1 --quiet origin "+${tagRef}:${tagRef}" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        $target = $tagRef
    } else {
        & git -C $AppDir fetch --depth 1 --quiet origin "+refs/heads/${RepoRef}:refs/remotes/origin/${RepoRef}" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "Could not fetch ref $RepoRef; using the checkout on disk."
            return
        }
        $target = "refs/remotes/origin/$RepoRef"
        $detached = $false
    }
    $head = (& git -C $AppDir rev-parse HEAD 2>$null | Select-Object -First 1)
    $targetSha = (& git -C $AppDir rev-parse $target 2>$null | Select-Object -First 1)
    if ($targetSha -and $head -ne $targetSha) {
        if ($detached) {
            & git -C $AppDir checkout --detach --quiet $target 2>$null | Out-Null
        } else {
            & git -C $AppDir checkout -B $RepoRef --quiet $target 2>$null | Out-Null
        }
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "Could not check out $RepoRef; using the checkout on disk."
            return
        }
        Write-Step "Checkout moved to $RepoRef ($($targetSha.Substring(0, [Math]::Min(12, $targetSha.Length))))"
    } elseif (-not $detached -and $branch -ne $RepoRef) {
        & git -C $AppDir checkout -B $RepoRef --quiet $target 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Step "Checkout attached to $RepoRef ($($targetSha.Substring(0, [Math]::Min(12, $targetSha.Length))))"
        }
    }
}

function Invoke-GitClone($Url, $Destination) {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        if (Test-Path $Destination) { Remove-Item -Recurse -Force $Destination -ErrorAction SilentlyContinue }
        Write-Step "Downloading Machina (attempt $attempt/3)"
        $job = Start-Job -ScriptBlock {
            param($u, $d, $r)
            & git clone --depth 1 --branch $r --progress $u $d 2>&1
        } -ArgumentList $Url, $Destination, $RepoRef
        $reducedMotion = $env:MACHINA_UI_REDUCED_MOTION
        if (-not $reducedMotion) { $reducedMotion = $env:AH_UI_REDUCED_MOTION }
        $animate = (-not [Console]::IsOutputRedirected) -and (-not $env:CI) -and ($reducedMotion -notin @("1", "true"))
        if ($animate) {
            $frames = @([char]0x28C0, [char]0x28E4, [char]0x28F6, [char]0x28FF)
            $tick = 0
            while ($job.State -eq "Running") {
                Write-Progress -Activity "Downloading Machina" -Status "$($frames[$tick % 4]) fetching repository" -PercentComplete -1
                $tick++
                Start-Sleep -Milliseconds 200
            }
            Write-Progress -Activity "Downloading Machina" -Completed
        }
        $output = Receive-Job -Job $job -Wait -AutoRemoveJob
        if ($LASTEXITCODE -eq 0 -and (Test-Path (Join-Path $Destination "pyproject.toml"))) {
            Write-Step "Repository downloaded"
            return
        }
        $output | ForEach-Object { Write-Host $_ -ForegroundColor DarkGray }
        if ($attempt -lt 3) { Write-Warn "Clone failed; retrying in $attempt second(s)"; Start-Sleep -Seconds $attempt }
    }
    Fail "git clone failed after 3 attempts. Check your network/proxy and retry."
}

function Find-Python {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"),
        (Join-Path $env:ProgramFiles "Python312\python.exe"),
        (Join-Path $env:ProgramFiles "Python311\python.exe")
    )
    $candidates += @("py", "python", "python3")
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { $command = $candidate } else {
            $found = Get-Command $candidate -ErrorAction SilentlyContinue
            if (-not $found) { continue }
            $command = $found.Source
        }
        try {
            $version = & $command -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and [version]$version -ge [version]"3.11") { return $command }
        } catch { }
    }
    return $null
}

function Find-Node {
    $candidates = @(
        (Join-Path $env:ProgramFiles "nodejs\node.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\nodejs\node.exe")
    )
    $candidates += @("node")
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) { $command = $candidate } else {
            $found = Get-Command $candidate -ErrorAction SilentlyContinue
            if (-not $found) { continue }
            $command = $found.Source
        }
        try {
            $version = (& $command --version).TrimStart("v")
            if ([version]$version -ge [version]"22.19") { return $command }
        } catch { }
    }
    return $null
}

function Get-EnvValue($Path, $Key) {
    if (-not (Test-Path $Path)) { return $null }
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match "^\s*$([regex]::Escape($Key))\s*=(.*)$") { return $matches[1].Trim() }
    }
    return $null
}

function Protect-EnvFile($Path) {
    # Restrict the .env (which holds secrets) to the current user plus the
    # service accounts that legitimately need it. Reset first so an explicit
    # Everyone/Users ACE on a migrated profile is removed, not just inherited
    # ones. Well-known SIDs keep this working on localized Windows where the
    # group names are translated. A failure must stop setup before secrets
    # are written.
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls $Path /reset 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not reset the ACL on $Path. Refusing to write secrets to an unprotected file."
    }
    & icacls $Path /inheritance:r /grant:r "*$($userSid):(F)" "*S-1-5-18:(F)" "*S-1-5-32-544:(F)" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not restrict the ACL on $Path. Refusing to write secrets to an unprotected file."
    }
}

function Set-EnvValue($Path, $Key, $Value) {
    $dir = Split-Path -Parent $Path
    if (-not $dir) { $dir = (Get-Location).Path }
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    # Create and lock down the target before it receives secret material.
    if (-not (Test-Path -LiteralPath $Path)) {
        New-Item -ItemType File -Force -Path $Path | Out-Null
    }
    Protect-EnvFile $Path
    $lines = @(Get-Content -LiteralPath $Path)
    $pattern = "^\s*$([regex]::Escape($Key))\s*="
    $found = $false
    $updated = foreach ($line in $lines) {
        if ($line -match $pattern) { $found = $true; "$Key=$Value" } else { $line }
    }
    if (-not $found) { $updated = @($updated) + "$Key=$Value" }
    # Write through a secured temp file so a crash never leaves a partially
    # written secret file, and replace atomically.
    $temp = Join-Path $dir (".machina-env-" + [guid]::NewGuid().ToString("N"))
    try {
        # Create and lock the temp before it ever receives a secret byte.
        New-Item -ItemType File -Force -Path $temp | Out-Null
        Protect-EnvFile $temp
        $updated | Set-Content -LiteralPath $temp -Encoding utf8
        Move-Item -LiteralPath $temp -Destination $Path -Force
    } finally {
        if (Test-Path -LiteralPath $temp) {
            Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
        }
    }
    Protect-EnvFile $Path
}

function New-HexSecret([int]$Bytes = 32) {
    $buffer = [byte[]]::new($Bytes)
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buffer)
    return ($buffer | ForEach-Object { $_.ToString("x2") }) -join ""
}

function New-Base64Secret([int]$Bytes = 32) {
    $buffer = [byte[]]::new($Bytes)
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buffer)
    return [Convert]::ToBase64String($buffer)
}

function Install-WingetPackage($Id, $Name) {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $winget) { return $false }
    Write-Step "Installing $Name with winget"
    & winget install --id $Id -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
    return ($LASTEXITCODE -eq 0)
}

function Find-ToolPath($Name, $Candidates) {
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($candidate in $Candidates) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

function Refresh-ToolPaths {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
        [Environment]::GetEnvironmentVariable("Path", "User")
}

function Ensure-UserPath($Directory) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @($userPath -split ";" | Where-Object { $_ })
    if ($parts -notcontains $Directory) {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $Directory) -join ";"), "User")
        Write-Step "Added $Directory to the user PATH (new terminals will see it)"
    }
    if (($env:Path -split ";") -notcontains $Directory) { $env:Path = "$env:Path;$Directory" }
}

function Start-DockerDesktop {
    & docker info *> $null
    if ($LASTEXITCODE -eq 0) { return $true }
    $paths = @(
        (Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"),
        (Join-Path $env:LOCALAPPDATA "Docker\Docker Desktop.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Docker\Docker\Docker Desktop.exe")
    )
    $exe = $paths | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $exe) { return $false }
    Write-Step "Starting Docker Desktop"
    Start-Process -FilePath $exe | Out-Null
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 2
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) { return $true }
    }
    return $false
}

function Install-DockerDesktopDirect {
    if ($env:MACHINA_AUTO_INSTALL_DOCKER -eq "0") { return $false }
    $url = "https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe"
    $installer = Join-Path $env:TEMP "DockerDesktopInstaller.exe"
    Write-Step "Downloading Docker Desktop from Docker"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try {
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
    } catch {
        Write-Warn "Could not download Docker Desktop: $($_.Exception.Message)"
        return $false
    }
    $signature = Get-AuthenticodeSignature $installer
    if ($signature.Status -ne "Valid") {
        Write-Warn "Docker Desktop installer signature was not valid; refusing to run it."
        Remove-Item $installer -Force -ErrorAction SilentlyContinue
        return $false
    }
    Write-Step "Installing Docker Desktop (Windows may ask for administrator permission)"
    $process = Start-Process -FilePath $installer -ArgumentList @("install", "--quiet", "--accept-license") -Wait -PassThru
    Remove-Item $installer -Force -ErrorAction SilentlyContinue
    if ($process.ExitCode -ne 0) {
        Write-Warn "Docker Desktop installer exited with code $($process.ExitCode). It may need a reboot."
        return $false
    }
    Refresh-ToolPaths
    $dockerBin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
    if (Test-Path (Join-Path $dockerBin "docker.exe")) { $env:Path = "$dockerBin;$env:Path" }
    return (Start-DockerDesktop)
}

function Ensure-Docker {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        Write-Warn "Docker Desktop is not installed; trying winget"
        if (-not (Install-WingetPackage "Docker.DockerDesktop" "Docker Desktop")) {
            Write-Warn "winget could not install Docker Desktop; trying the official installer"
            return (Install-DockerDesktopDirect)
        }
        Refresh-ToolPaths
        $docker = Get-Command docker -ErrorAction SilentlyContinue
        if (-not $docker) {
            $dockerBin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
            if (Test-Path (Join-Path $dockerBin "docker.exe")) { $env:Path = "$dockerBin;$env:Path" }
            $docker = Get-Command docker -ErrorAction SilentlyContinue
        }
        if (-not $docker) {
            Write-Warn "Docker Desktop was installed but is not usable yet; it may need a reboot."
            return $false
        }
    }
    return (Start-DockerDesktop)
}

function Test-LocalPortInUse([int]$Port) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    return ($listeners.Count -gt 0)
}

function Select-DockerDbPort {
    foreach ($candidate in 5432..5440) {
        if (-not (Test-LocalPortInUse $candidate)) { return $candidate }
    }
    return 5432
}

function Get-DockerDbPort($Name) {
    $mapping = (& docker port $Name 5432/tcp 2>$null | Select-Object -First 1)
    if ($mapping -match ':(\d+)\s*$') { return [int]$Matches[1] }
    return 5432
}

function Test-InstallerDefaultDb($EnvFile) {
    $url = Get-EnvValue $EnvFile "DATABASE_URL"
    if (-not $url) { return $true }
    return ($url -match '^postgres(?:ql)?://[^@]+@(?:127\.0\.0\.1|localhost):\d+/machina(?:\?.*)?$')
}

function Start-DockerDatabase($EnvFile) {
    if (-not (Test-InstallerDefaultDb $EnvFile)) {
        Write-Warn "DATABASE_URL points at a custom PostgreSQL; not replacing it with Docker."
        return $false
    }
    if (-not (Ensure-Docker)) { return $false }
    $name = "machina-db"
    $exists = ((& docker ps -a --filter "name=^/$name$" --format "{{.Names}}" 2>$null) -join "").Trim()
    if (-not $exists) {
        $port = Select-DockerDbPort
        $password = New-HexSecret 16
        Write-Step "Starting PostgreSQL with Docker on 127.0.0.1:$port"
        & docker volume create machina-pgdata *> $null
        & docker run -d --name $name --restart unless-stopped -v machina-pgdata:/var/lib/postgresql/data -e POSTGRES_USER=postgres -e "POSTGRES_PASSWORD=$password" -e POSTGRES_DB=machina -p "127.0.0.1:${port}:5432" pgvector/pgvector:pg16@sha256:7b822b0aac60967beb1ea5e576b8602c94c300a157d187f385ae3e0da199b90a | Out-Null
        if ($LASTEXITCODE -ne 0) { return $false }
    } else {
        & docker update --restart unless-stopped $name *> $null
        & docker start $name *> $null
        $port = Get-DockerDbPort $name
        $inspect = (& docker inspect -f "{{range .Config.Env}}{{println .}}{{end}}" $name)
        $password = ($inspect | Where-Object { $_ -match "^POSTGRES_PASSWORD=" } | ForEach-Object { $_.Substring(18) } | Select-Object -First 1)
    }
    if (-not $password) { return $false }
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        & docker exec $name pg_isready -U postgres *> $null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) {
        Write-Warn "PostgreSQL did not become ready; the volume was not deleted."
        return $false
    }
    # The image applies POSTGRES_PASSWORD only to an empty volume. Align the
    # role through the container's trusted local socket before advertising
    # the URL, so an existing machina-pgdata volume is not locked out.
    $escapedPassword = $password.Replace("'", "''")
    $passwordSql = "ALTER USER postgres PASSWORD '$escapedPassword';"
    $passwordSql | & docker exec -i $name psql -U postgres -d postgres -v ON_ERROR_STOP=1 *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "Could not align the Postgres role password; the data volume was not deleted."
        return $false
    }
    Set-EnvValue $EnvFile "MACHINA_DB_PORT" "$port"
    Set-EnvValue $EnvFile "DATABASE_URL" "postgresql://postgres:$password@127.0.0.1:$port/machina"
    return $true
}

Write-Banner
Write-Stage "Prepare the runtime"
Write-Step "Detected OS: Windows"
Write-Step "PowerShell $($PSVersionTable.PSVersion)"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Warn "Git for Windows is required; trying winget"
    Install-WingetPackage "Git.Git" "Git for Windows" | Out-Null
    Refresh-ToolPaths
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "Git for Windows is required: winget install --id Git.Git -e"
}

$python = Find-Python
if (-not $python) {
    Write-Warn "Python 3.11+ was not found; trying winget"
    Install-WingetPackage "Python.Python.3.12" "Python 3.12" | Out-Null
    Refresh-ToolPaths
    $python = Find-Python
}
if (-not $python) { Fail "Python 3.11+ is required: winget install --id Python.Python.3.12 -e" }
Write-Step "Python: $python"

$node = Find-Node
if (-not $node -and -not $NoUI) {
    Write-Warn "Node.js 22.19+ was not found; trying winget"
    Install-WingetPackage "OpenJS.NodeJS.LTS" "Node.js LTS" | Out-Null
    Refresh-ToolPaths
    $node = Find-Node
}
if (-not $node) {
    if (-not $NoUI) {
        Write-Warn "Node.js 22.19+ is unavailable; installing the backend without the terminal UI."
        $NoUI = $true
    }
} else {
    Write-Step "Node.js: $(& $node --version)"
}

# OpenCLI is optional (the private browser handles the public web), but install
# the CLI when npm is available so signed-in Chrome is one explicit extension
# step, not a package-management step.
$npmCli = if ($node) { Join-Path (Split-Path $node) "npm.cmd" } else { $null }
if ($npmCli -and (Test-Path $npmCli) -and -not (Get-Command opencli -ErrorAction SilentlyContinue)) {
    Write-Step "Installing optional OpenCLI"
    & $npmCli install -g @jackwener/opencli
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "OpenCLI install failed; Machina's private browser still works without it."
    }
}

$cwdLooksLikeRepo = (Test-Path ".\pyproject.toml") -and (Test-Path ".\machina") -and (Test-Path ".\ui")
if ($cwdLooksLikeRepo) {
    $AppDir = (Get-Location).Path
    Write-Step "Using current checkout: $AppDir"
    if (-not $PreviousHead) {
    $PreviousHead = Get-GitHead $AppDir
}
    Sync-Checkout $AppDir
} else {
    $AppDir = [System.IO.Path]::GetFullPath($InstallDir)
    if (Test-Path $AppDir) {
        if (Test-Path (Join-Path $AppDir "pyproject.toml")) {
            Write-Step "Using existing checkout: $AppDir"
            if (-not $PreviousHead) {
    $PreviousHead = Get-GitHead $AppDir
}
            Sync-Checkout $AppDir
        } else {
            Fail "Install directory exists but is not a Machina checkout: $AppDir"
        }
    } else {
        Invoke-GitClone $RepoUrl $AppDir
    }
}
Set-Location $AppDir
if (-not (Test-Path ".\pyproject.toml")) { Fail "Machina checkout is missing pyproject.toml" }
if (-not $PreviousHead) {
    $PreviousHead = Get-GitHead $AppDir
}

$venv = Join-Path $AppDir ".venv"
$venvPython = Join-Path $venv "Scripts\python.exe"
if (Test-Path $venvPython) {
    # Extension packages (asyncpg, cryptography) are ABI-specific. A venv
    # created by an older Python can import broken or missing extension
    # modules after an installer upgrade; rebuild it instead of layering
    # packages onto an incompatible interpreter.
    $venvVersion = (& $venvPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null)
    $wantVersion = (& $python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null)
    if ($venvVersion -and $wantVersion -and $venvVersion -ne $wantVersion) {
        Write-Warn "Existing .venv uses Python $venvVersion but $wantVersion is selected; rebuilding it"
        Remove-Item -Recurse -Force $venv
    }
}
if (-not (Test-Path $venvPython)) {
    Write-Step "Creating virtualenv (.venv)"
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPython)) {
        Fail "Could not create .venv. Run 'py -3.12 -m venv .venv' and retry; Python must include venv/ensurepip support."
    }
}
function Install-ProjectDependencies($VenvPython, $PythonPackage) {
    # Match the shell installer: install the release-tested resolution from
    # uv.lock (with hashes), then add the editable project without letting pip
    # re-resolve the locked dependencies.
    # uv and pip write progress/warnings to stderr. Under the installer's
    # global ErrorActionPreference=Stop, Windows PowerShell turns that into a
    # NativeCommandError before the exit code can be checked. Scope Continue
    # here and verify every exit code explicitly.
    $ErrorActionPreference = "Continue"
    $requirements = Join-Path $env:TEMP ("machina-requirements-" + [guid]::NewGuid().ToString("N") + ".txt")
    $uvCommand = @()
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        $uvCommand = @($uv.Source)
    } else {
        & $VenvPython -m pip install --quiet "uv==0.11.7" 2>$null
        if ($LASTEXITCODE -eq 0) { $uvCommand = @($VenvPython, "-m", "uv") }
    }
    if ($uvCommand.Count -gt 0 -and (Test-Path "uv.lock")) {
        $uvArgs = @("export", "--locked", "--no-emit-project", "--extra", "browser")
        if ($Dev) { $uvArgs += @("--extra", "dev") }
        $uvArgs += @("-o", $requirements)
        $head = $uvCommand[0]
        $tail = @()
        if ($uvCommand.Count -gt 1) { $tail = $uvCommand[1..($uvCommand.Count - 1)] }
        & $head @tail @uvArgs 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Remove-Item $requirements -Force -ErrorAction SilentlyContinue
            throw "uv.lock is stale or could not be exported; run 'uv lock' in $AppDir before installing."
        }
        & $VenvPython -m pip install --quiet --require-hashes -r $requirements
        $locked = ($LASTEXITCODE -eq 0)
        Remove-Item $requirements -Force -ErrorAction SilentlyContinue
        if (-not $locked) {
            throw "Locked dependency verification failed; refusing to fall back to an unverified install."
        }
        & $VenvPython -m pip install --quiet --no-deps -e $PythonPackage
        return ($LASTEXITCODE -eq 0)
    }
    Write-Warn "uv or uv.lock unavailable; falling back to a resolved pip install"
    & $VenvPython -m pip install -e $PythonPackage
    return ($LASTEXITCODE -eq 0)
}

Write-Step "Installing Machina"
& $venvPython -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Fail "pip upgrade failed" }
$extras = @("browser")
if ($Dev) { $extras += "dev" }
$pythonPackage = ".[$($extras -join ',')]"
if (-not (Install-ProjectDependencies $venvPython $pythonPackage)) { Fail "Machina dependency installation failed" }

# A previous interrupted install can leave a partial package in site-packages
# (for example asyncpg without its exceptions module). Verify the imports the
# CLI actually needs and rebuild the venv once before declaring success.
& $venvPython -c "import typer, asyncpg, fastapi" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Warn "The virtualenv has broken packages; rebuilding it"
    Remove-Item -Recurse -Force $venv
    & $python -m venv $venv
    & $venvPython -m pip install --quiet --upgrade pip
    if (-not (Install-ProjectDependencies $venvPython $pythonPackage)) { Fail "Machina dependency installation failed after rebuilding .venv" }
    & $venvPython -c "import typer, asyncpg, fastapi" 2>$null
    if ($LASTEXITCODE -ne 0) { Fail "Python packages are still broken after rebuilding .venv; check antivirus/Python 3.12 installation and retry." }
}

$machina = Join-Path $venv "Scripts\machina.exe"
if (-not (Test-Path $machina)) { Fail "Installation completed but machina.exe was not created" }

# The private browser is a core web backend, not a UI extra. Provision it even
# for backend-only installs so `computer` can browse without an extension.
Write-Stage "Build the workbench"
Write-Step "Provisioning and checking the private browser"
& $venvPython -m machina.browser_setup
if ($LASTEXITCODE -ne 0) { Fail "The browser verifier failed its Setup check." }

if (-not $NoUI) {
    Write-Step "Installing UI dependencies"
    $npm = Join-Path (Split-Path $node) "npm.cmd"
    if (-not (Test-Path $npm)) { $npm = "npm" }
    & $npm ci --ignore-scripts --prefix ui
    if ($LASTEXITCODE -ne 0) { Fail "UI dependency installation failed; retry with `$env:MACHINA_NO_UI=1` for backend only." }
}

$envFile = if ($env:MACHINA_ENV_FILE) { [System.IO.Path]::GetFullPath($env:MACHINA_ENV_FILE) } else { Join-Path $AppDir ".env" }
if (-not (Test-Path $envFile)) {
    Copy-Item ".env.example" $envFile
    Write-Step "Created $envFile"
} else {
    Write-Step "Keeping existing $envFile (filling missing values only)"
}
foreach ($key in @("MACHINA_API_KEY", "MACHINA_PROVENANCE_KEY")) {
    $value = Get-EnvValue $envFile $key
    if (-not $value -or $value -in @("replace-with-a-long-random-key", "replace-with-a-separate-long-random-key", "sk-or-...", "sk-...")) {
        Set-EnvValue $envFile $key (New-HexSecret)
        Write-Step "Generated random $key"
    }
}
$oauth = Get-EnvValue $envFile "MACHINA_OAUTH_MASTER_KEY"
if (-not $oauth -or $oauth -eq "replace-with-a-base64-32-byte-key") {
    Set-EnvValue $envFile "MACHINA_OAUTH_MASTER_KEY" (New-Base64Secret)
    Write-Step "Generated MACHINA_OAUTH_MASTER_KEY"
}
if (-not (Get-EnvValue $envFile "DATABASE_URL")) { Set-EnvValue $envFile "DATABASE_URL" $DefaultDb }
$installCommit = Get-GitHead $AppDir
$pin = Get-EnvValue $envFile "MACHINA_UPDATE_PIN"
$pinManaged = Get-EnvValue $envFile "MACHINA_INSTALL_PIN_MANAGED"
if ($RepoRef -eq "main") {
    Set-EnvValue $envFile "MACHINA_UPDATE_PIN" ""
    Set-EnvValue $envFile "MACHINA_INSTALL_PIN_MANAGED" "0"
    Set-EnvValue $envFile "MACHINA_UPDATE_ALLOW_UNPINNED" "1"
    Write-Step "Tracking main for auto-update"
} elseif ($installCommit -and (-not $pin -or $pinManaged -eq "1" -or ($PreviousHead -and $pin -eq $PreviousHead))) {
    Set-EnvValue $envFile "MACHINA_INSTALL_PIN_MANAGED" "1"
    Set-EnvValue $envFile "MACHINA_UPDATE_PIN" $installCommit
    Write-Step "Pinned auto-update to installed commit $($installCommit.Substring(0, [Math]::Min(12, $installCommit.Length)))"
}
Protect-EnvFile $envFile
$env:MACHINA_ENV_FILE = $envFile

$wizardSetup = (-not $SkipInit) -and (-not $NoUI) -and (-not $PackageInstall) `
    -and [Environment]::UserInteractive -and (-not [Console]::IsInputRedirected) `
    -and (-not [Console]::IsOutputRedirected)
if ($wizardSetup) {
    $previousSetupContinues = $env:MACHINA_SETUP_CONTINUES
    try {
        $env:MACHINA_SETUP_CONTINUES = "1"
        & $machina setup --wizard --skip-init --interop none
        if ($LASTEXITCODE -ne 0) { Fail "Setup stopped. Re-run the installer to continue." }
    } finally {
        $env:MACHINA_SETUP_CONTINUES = $previousSetupContinues
    }
}

$databaseReady = $null
if (-not $SkipInit) {
    $databaseReady = $false
    Write-Stage "Prepare storage"
    Write-Step "Initializing the database schema"
    & $machina init
    if ($LASTEXITCODE -eq 0) {
        $databaseReady = $true
        Write-Step "Database schema ready"
    } elseif ((Get-EnvValue $envFile 'MACHINA_DB_BACKEND') -notin @("native", "existing")) {
        Write-Step "Trying the managed Docker PostgreSQL fallback"
        if (Start-DockerDatabase $envFile) {
            Write-Step "Docker PostgreSQL ready; retrying schema initialization"
            & $machina init
            if ($LASTEXITCODE -eq 0) {
                $databaseReady = $true
                Write-Step "Database schema ready"
            }
        }
        if (-not $databaseReady) {
            Write-Warn "The database is not ready yet."
            Write-Warn "Start Docker Desktop or check the PostgreSQL server for pgvector."
            Write-Warn "Then re-run: `"$machina`" init"
        }
    }
} else {
    Write-Step "Skipping database initialization"
}

if ((-not $SkipInit) -and ($databaseReady -eq $true) -and (-not $wizardSetup)) {
    Write-Step "Applying setup defaults"
    & $machina setup --non-interactive --skip-init --interop none
    if ($LASTEXITCODE -ne 0) {
        Fail "Machina files were installed, but setup did not finish. Re-run: `"$machina`" setup"
    }
}

if ($SkipInit) {
    Write-Step "Skipping doctor until guided Setup provisions the database"
} else {
    & $machina doctor
}
Ensure-UserPath (Join-Path $venv "Scripts")
if ($databaseReady -eq $false) {
    Fail "Machina files were installed, but the database is not ready. Fix the database issue above, then run: `"$machina`" init"
}
if ($PackageInstall) { return }

Write-Host ""
if ($SkipInit) {
    Write-Host "Machina files installed. Database initialization skipped."
    Write-Host "Next: machina init, then machina"
} else {
    Write-Host "Machina is ready."
    if ($wizardSetup) {
        Write-Host "Opening the workbench..."
        & $machina
        exit $LASTEXITCODE
    }
    Write-Host "Start it with:"
    Write-Host "  machina"
}
Write-Host ""
Write-Host "If this PowerShell window does not know 'machina' yet, open a new terminal."
Write-Host "Docs: https://github.com/kiazh/Machina-Harness#get-started"
