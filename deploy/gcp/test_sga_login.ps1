<#
.SYNOPSIS
    Runs the job image once on Cloud Run with a command that only logs in to SGA.

.DESCRIPTION
    Answers one question before anything else is migrated: does the SGA API
    accept requests from Google's egress addresses?

    Creates (or updates) a separate Cloud Run job, sga-login-check, from the most
    recently pushed image, with only the SGA secrets, and runs
    `python -m scripts.check_sga_login`: exactly one authentication request, no
    retry, nothing extracted or written. The egress IP it left from is logged.

    Requires setup.ps1 to have run at least with -InfraOnly (image + secrets + service account).

.PARAMETER Empresa
    Whose SGA credentials to test: company (default) or guardian. Guardian's
    secrets must exist (setup.ps1 -Empresas company,guardian).

.EXAMPLE
    .\deploy\gcp\test_sga_login.ps1 -ProjectId my-project

.EXAMPLE
    .\deploy\gcp\test_sga_login.ps1 -ProjectId my-project -Empresa guardian
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')][string]$ProjectId,
    [string]$Region = 'southamerica-east1',
    [ValidateSet('company', 'guardian')][string]$Empresa = 'company'
)

. "$PSScriptRoot\common.ps1"

Assert-Tool gcloud

$image = Get-LatestImage -ProjectId $ProjectId -Region $Region
# Only the tested company's SGA secrets (plus the shared base URL).
$secrets = Get-SecretEnvMapping -ProjectId $ProjectId -Empresas @($Empresa) -SgaOnly
Write-Host "Image: $image | Empresa: $Empresa"

Invoke-Cli gcloud @('run', 'jobs', 'deploy', $LoginCheckJobName, "--image=$image", "--region=$Region",
    "--project=$ProjectId", "--service-account=$(Get-RuntimeSaEmail -ProjectId $ProjectId)",
    '--tasks=1', '--max-retries=0', '--task-timeout=300s', '--cpu=1', '--memory=512Mi',
    '--command=python', "--args=-m,scripts.check_sga_login,$Empresa", "--set-secrets=$secrets") | Out-Null

Write-Host "`nRunning $LoginCheckJobName (one SGA request)..." -ForegroundColor Cyan
$previous = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& gcloud run jobs execute $LoginCheckJobName "--region=$Region" "--project=$ProjectId" --wait
$exitCode = $LASTEXITCODE
$ErrorActionPreference = $previous

# Cloud Logging takes a few seconds to index the lines of a finished execution.
Start-Sleep -Seconds 15
# No double quotes in the filter: Windows PowerShell 5.1 strips them from
# arguments passed to native commands.
$filter = 'resource.type=cloud_run_job AND resource.labels.job_name={0}' -f $LoginCheckJobName
Invoke-Cli gcloud @('logging', 'read', $filter, "--project=$ProjectId", '--freshness=15m', '--order=asc',
    '--limit=50', '--format=value(timestamp,severity,jsonPayload.message,textPayload)')

if ($exitCode -eq 0) {
    Write-Host "`nSGA accepted the login from Cloud Run. Next: setup.ps1 without -InfraOnly." -ForegroundColor Green
} else {
    Write-Host "`nThe login failed. Read the lines above: HTTP 401/403 from an allow-list means the source" -ForegroundColor Red
    Write-Host 'must accept the egress IP logged above (Cloud Run egress is not fixed without Cloud NAT).' -ForegroundColor Red
    exit 1
}
