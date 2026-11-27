# Helpers shared by setup.ps1 and test_sga_login.ps1. Dot-source it.
#
# Every gcloud/bq call goes through Invoke-Cli, which throws on a non-zero exit:
# a provisioning step that failed must stop the script, not scroll past.
# Arguments are always passed in --flag=value form, quoted, so PowerShell never
# reinterprets a comma, a parenthesis or a dash inside them.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Resource names. Not secret; kept here so both scripts agree on them.
$script:RepoName          = 'sga'
$script:ImageName         = 'sga-pipeline'
$script:JobName           = 'sga-pipeline'
$script:LoginCheckJobName = 'sga-login-check'
$script:SchedulerJobName  = 'sga-pipeline-daily'
$script:RuntimeSaName     = 'sga-pipeline'
$script:SchedulerSaName   = 'sga-scheduler'
$script:Datasets          = @('raw', 'analytics')

# env var in the container -> Secret Manager secret. Values are typed in
# interactively by setup.ps1, never passed on a command line or stored in a file.
$script:SecretMap = [ordered]@{
    'API_BASE_URL'          = @{ Secret = 'sga-api-base-url';      Required = $true;  Sga = $true  }
    'API_KEY'               = @{ Secret = 'sga-api-key';           Required = $true;  Sga = $true  }
    'SYSTEM_USER'           = @{ Secret = 'sga-system-user';       Required = $true;  Sga = $true  }
    'SYSTEM_PASSWORD'       = @{ Secret = 'sga-system-password';   Required = $true;  Sga = $true  }
    'DISCORD_WEBHOOK_URL'   = @{ Secret = 'discord-webhook-url';   Required = $true;  Sga = $false }
    # Optional at first setup so the infrastructure and the login test do not
    # wait on a healthchecks.io account; add it with -UpdateSecrets before the
    # job goes on schedule, since it is the only alert for a run that never starts.
    'HEALTHCHECK_URL'       = @{ Secret = 'healthcheck-url';       Required = $false; Sga = $false }
    'DISCORD_ALERT_USER_ID' = @{ Secret = 'discord-alert-user-id'; Required = $false; Sga = $false }
}

function Assert-Tool {
    param([string]$Name)
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "'$Name' not found on PATH. Install the Google Cloud SDK (winget install Google.CloudSDK) and open a new terminal."
    }
}

function Invoke-Cli {
    # Runs a native command and throws when it fails. Output is returned.
    param([string]$Exe, [string[]]$Arguments)
    $output = & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Exe $($Arguments[0..([Math]::Min(2, $Arguments.Count - 1))] -join ' ') ... failed with exit code $LASTEXITCODE."
    }
    return $output
}

function Test-Cli {
    # True when the command succeeds. Used for "does it exist yet?" probes, so
    # their expected NOT_FOUND errors are swallowed instead of stopping the script.
    param([string]$Exe, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Get-RuntimeSaEmail { param([string]$ProjectId) "$script:RuntimeSaName@$ProjectId.iam.gserviceaccount.com" }
function Get-SchedulerSaEmail { param([string]$ProjectId) "$script:SchedulerSaName@$ProjectId.iam.gserviceaccount.com" }
function Get-ImageBase { param([string]$ProjectId, [string]$Region) "$Region-docker.pkg.dev/$ProjectId/$script:RepoName/$script:ImageName" }

function Test-SecretHasVersion {
    param([string]$ProjectId, [string]$Secret)
    if (-not (Test-Cli gcloud @('secrets', 'describe', $Secret, "--project=$ProjectId"))) { return $false }
    $versions = Invoke-Cli gcloud @('secrets', 'versions', 'list', $Secret, "--project=$ProjectId",
        '--filter=state:ENABLED', '--limit=1', '--format=value(name)')
    return [bool]$versions
}

function Get-SecretEnvMapping {
    # "ENV=secret:latest,..." for every secret that has an enabled version.
    param([string]$ProjectId, [switch]$SgaOnly)
    $pairs = foreach ($envVar in $script:SecretMap.Keys) {
        $entry = $script:SecretMap[$envVar]
        if ($SgaOnly -and -not $entry.Sga) { continue }
        if (Test-SecretHasVersion -ProjectId $ProjectId -Secret $entry.Secret) {
            "$envVar=$($entry.Secret):latest"
        } elseif ($entry.Required) {
            throw "Secret '$($entry.Secret)' ($envVar) has no version. Run setup.ps1 first."
        }
    }
    return ($pairs -join ',')
}

function Get-LatestImage {
    # Fully qualified reference, by digest, of the most recently pushed image.
    param([string]$ProjectId, [string]$Region)
    $base = Get-ImageBase -ProjectId $ProjectId -Region $Region
    $digest = Invoke-Cli gcloud @('artifacts', 'docker', 'images', 'list', $base, "--project=$ProjectId",
        '--sort-by=~UPDATE_TIME', '--limit=1', '--format=value(version)')
    if (-not $digest) { throw "No image found at $base. Run setup.ps1 first (it builds and pushes one)." }
    return "$base@$digest"
}
