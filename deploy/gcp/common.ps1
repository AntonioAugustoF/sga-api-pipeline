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
# One raw dataset per company (same layout, sql/ddl/bigquery/010_raw_schema.sql),
# one analytics dataset for all of them. Every raw dataset is created even while
# its company is disabled, so enabling it later is only a change of -Empresas.
$script:KnownEmpresas     = @('company', 'guardian')
$script:RawDatasets       = [ordered]@{ company = 'raw'; guardian = 'raw_guardian' }
$script:Datasets          = @($script:RawDatasets.Values) + @('analytics')

# env var in the container -> Secret Manager secret. Values are typed in
# interactively by setup.ps1, never passed on a command line or stored in a file.
# Empresa: the company the secret belongs to; it is asked for, and handed to the
# job, only when that company is enabled. $null: needed whatever is enabled.
# API_BASE_URL is the shared Hinova host; Guardian may override it.
$script:SecretMap = [ordered]@{
    'API_BASE_URL'             = @{ Secret = 'sga-api-base-url';             Required = $true;  Sga = $true;  Empresa = $null }
    'API_KEY'                  = @{ Secret = 'sga-api-key';                  Required = $true;  Sga = $true;  Empresa = 'company' }
    'SYSTEM_USER'              = @{ Secret = 'sga-system-user';              Required = $true;  Sga = $true;  Empresa = 'company' }
    'SYSTEM_PASSWORD'          = @{ Secret = 'sga-system-password';          Required = $true;  Sga = $true;  Empresa = 'company' }
    'GUARDIAN_API_KEY'         = @{ Secret = 'sga-guardian-api-key';         Required = $true;  Sga = $true;  Empresa = 'guardian' }
    'GUARDIAN_SYSTEM_USER'     = @{ Secret = 'sga-guardian-system-user';     Required = $true;  Sga = $true;  Empresa = 'guardian' }
    'GUARDIAN_SYSTEM_PASSWORD' = @{ Secret = 'sga-guardian-system-password'; Required = $true;  Sga = $true;  Empresa = 'guardian' }
    'GUARDIAN_API_BASE_URL'    = @{ Secret = 'sga-guardian-api-base-url';    Required = $false; Sga = $true;  Empresa = 'guardian' }
    'DISCORD_WEBHOOK_URL'      = @{ Secret = 'discord-webhook-url';          Required = $true;  Sga = $false; Empresa = $null }
    # Optional at first setup so the infrastructure and the login test do not
    # wait on a healthchecks.io account; add it with -UpdateSecrets before the
    # job goes on schedule, since it is the only alert for a run that never starts.
    'HEALTHCHECK_URL'          = @{ Secret = 'healthcheck-url';              Required = $false; Sga = $false; Empresa = $null }
    'DISCORD_ALERT_USER_ID'    = @{ Secret = 'discord-alert-user-id';        Required = $false; Sga = $false; Empresa = $null }
}

function Assert-Empresas {
    # Same rules as EMPRESAS in infra/config.py: known names, no duplicates, not empty.
    param([string[]]$Empresas)
    if (-not $Empresas -or $Empresas.Count -eq 0) { throw 'At least one empresa is required.' }
    $unknown = @($Empresas | Where-Object { $script:KnownEmpresas -notcontains $_ })
    if ($unknown.Count -gt 0) { throw "Unknown empresa(s): $($unknown -join ', '). Known: $($script:KnownEmpresas -join ', ')." }
    $duplicated = @($Empresas | Group-Object | Where-Object { $_.Count -gt 1 } | ForEach-Object { $_.Name })
    if ($duplicated.Count -gt 0) { throw "Empresa(s) listed more than once: $($duplicated -join ', ')." }
}

function Test-SecretApplies {
    # True when the secret is needed for this set of companies.
    param([hashtable]$Entry, [string[]]$Empresas)
    return (-not $Entry.Empresa) -or ($Empresas -contains $Entry.Empresa)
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
    # "ENV=secret:latest,..." for every secret of the enabled companies that has
    # an enabled version. A disabled company's secrets are not handed to the job.
    param([string]$ProjectId, [string[]]$Empresas = @('company'), [switch]$SgaOnly)
    $pairs = foreach ($envVar in $script:SecretMap.Keys) {
        $entry = $script:SecretMap[$envVar]
        if ($SgaOnly -and -not $entry.Sga) { continue }
        if (-not (Test-SecretApplies -Entry $entry -Empresas $Empresas)) { continue }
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
