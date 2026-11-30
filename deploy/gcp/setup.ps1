<#
.SYNOPSIS
    Provisions (or updates) everything the nightly pipeline needs on Google Cloud.

.DESCRIPTION
    Idempotent: every step checks what already exists and only creates or
    updates what is missing, so the script can be re-run after any change.

      1. enables the APIs
      2. Artifact Registry repository for the image
      3. service accounts: sga-pipeline (runs the job) and sga-scheduler (starts it)
      4. BigQuery datasets raw, raw_guardian and analytics, in the region, and
         the raw tables (payloads, batches) in each raw dataset
      5. least-privilege IAM
      6. Secret Manager secrets, typed in interactively
      7. builds and pushes the image with Cloud Build
      8. Cloud Run Job (skipped with -InfraOnly)
      9. Cloud Scheduler at 04:00 America/Sao_Paulo (skipped with -InfraOnly)
     10. budget alert on the billing account (best effort)

    Secret values are read with Read-Host -AsSecureString and written to gcloud
    through stdin. They never appear on a command line, in a file, or in the
    shell history.

.PARAMETER ProjectId
    The Google Cloud project id.

.PARAMETER Region
    Region for every regional resource. Default southamerica-east1 (Sao Paulo).

.PARAMETER BillingAlert
    Monthly budget, in US dollars, for the alert on the project. 0 skips it.

.PARAMETER InfraOnly
    Stops after building the image: no pipeline job and no schedule. Use it on
    the first run, then test_sga_login.ps1, then run again without it.

.PARAMETER UpdateSecrets
    Asks again for secrets that already have a value, to rotate them.

.PARAMETER Empresas
    Companies the job extracts, in order: company, guardian. Default company
    only. Passed to the job as EMPRESAS. A company's SGA secrets are asked for,
    and handed to the job, only when it is listed. Both raw datasets are
    created regardless.

.EXAMPLE
    .\deploy\gcp\setup.ps1 -ProjectId my-project -InfraOnly

.EXAMPLE
    .\deploy\gcp\setup.ps1 -ProjectId my-project -Empresas company,guardian
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z][a-z0-9-]{4,28}[a-z0-9]$')][string]$ProjectId,
    [string]$Region = 'southamerica-east1',
    [ValidateRange(0, 10000)][double]$BillingAlert = 1,
    [switch]$InfraOnly,
    [switch]$UpdateSecrets,
    [ValidateSet('company', 'guardian')][string[]]$Empresas = @('company')
)

. "$PSScriptRoot\common.ps1"

Assert-Empresas -Empresas $Empresas

$RepoRoot = (Resolve-Path "$PSScriptRoot\..\..").Path
$RuntimeSa = Get-RuntimeSaEmail -ProjectId $ProjectId
$SchedulerSa = Get-SchedulerSaEmail -ProjectId $ProjectId

# The runner enforces its own 6h timeout and sends the alert. Cloud Run's is a
# little longer, so it only acts as a backstop: if both were 6h, Cloud Run could
# kill the container first and the run would end without a Discord alert.
$RunTimeoutSeconds = 21600
$TaskTimeout = '22500s'

function Write-Step { param([string]$Message) Write-Host "`n==> $Message" -ForegroundColor Cyan }

Assert-Tool gcloud
Assert-Tool bq

$account = Invoke-Cli gcloud @('config', 'get-value', 'account')
if (-not $account) { throw 'No active gcloud account. Run: gcloud auth login' }
Write-Host "Account: $account | Project: $ProjectId | Region: $Region | Empresas: $($Empresas -join ',')"

# ---------------------------------------------------------------------------
Write-Step 'Enabling APIs'
$apis = @(
    'bigquery.googleapis.com', 'run.googleapis.com', 'cloudscheduler.googleapis.com',
    'secretmanager.googleapis.com', 'artifactregistry.googleapis.com', 'cloudbuild.googleapis.com',
    'iam.googleapis.com', 'billingbudgets.googleapis.com', 'cloudbilling.googleapis.com'
)
Invoke-Cli gcloud (@('services', 'enable') + $apis + @("--project=$ProjectId")) | Out-Null

# ---------------------------------------------------------------------------
Write-Step 'Artifact Registry repository'
if (-not (Test-Cli gcloud @('artifacts', 'repositories', 'describe', $RepoName, "--location=$Region", "--project=$ProjectId"))) {
    Invoke-Cli gcloud @('artifacts', 'repositories', 'create', $RepoName, '--repository-format=docker',
        "--location=$Region", "--project=$ProjectId", '--description=SGA pipeline images') | Out-Null
}

# ---------------------------------------------------------------------------
Write-Step 'Service accounts'
foreach ($sa in @(
        @{ Name = $RuntimeSaName; Display = 'SGA pipeline (Cloud Run Job)' },
        @{ Name = $SchedulerSaName; Display = 'SGA pipeline scheduler' })) {
    $email = "$($sa.Name)@$ProjectId.iam.gserviceaccount.com"
    if (-not (Test-Cli gcloud @('iam', 'service-accounts', 'describe', $email, "--project=$ProjectId"))) {
        Invoke-Cli gcloud @('iam', 'service-accounts', 'create', $sa.Name, "--display-name=$($sa.Display)",
            "--project=$ProjectId") | Out-Null
    }
}

# ---------------------------------------------------------------------------
Write-Step 'BigQuery datasets'
foreach ($dataset in $Datasets) {
    if (-not (Test-Cli bq @("--project_id=$ProjectId", 'show', '--dataset', "${ProjectId}:$dataset"))) {
        Invoke-Cli bq @("--project_id=$ProjectId", "--location=$Region", 'mk', '--dataset',
            "--description=SGA pipeline: $dataset", "${ProjectId}:$dataset") | Out-Null
    }
}

# The raw tables, from the same versioned DDL infra/bq_raw_writer.py renders.
# CREATE ... IF NOT EXISTS: a no-op on a dataset that already has them.
$rawDdl = Get-Content -Raw -Encoding UTF8 (Join-Path $RepoRoot 'sql\ddl\bigquery\010_raw_schema.sql')
$rawDdl = (($rawDdl -split "`r?`n") | Where-Object { $_ -notmatch '^\s*--' }) -join ' '
foreach ($rawDataset in $RawDatasets.Values) {
    $ddl = $rawDdl.Replace('__PROJECT__', $ProjectId).Replace('__DATASET__', $rawDataset).Replace('__LOCATION__', $Region)
    Invoke-Cli bq @("--project_id=$ProjectId", "--location=$Region", 'query', '--nouse_legacy_sql', $ddl) | Out-Null
}

# ---------------------------------------------------------------------------
Write-Step 'IAM (least privilege)'
# Write access to the pipeline's datasets only, not to every dataset in the project.
# GRANT is idempotent: granting a role already held is a no-op.
foreach ($dataset in $Datasets) {
    $grant = 'GRANT `roles/bigquery.dataEditor` ON SCHEMA `{0}`.{1} TO ''serviceAccount:{2}''' -f $ProjectId, $dataset, $RuntimeSa
    Invoke-Cli bq @("--project_id=$ProjectId", "--location=$Region", 'query', '--nouse_legacy_sql', $grant) | Out-Null
}
# Running query jobs is a project-level permission; it grants no data access.
Invoke-Cli gcloud @('projects', 'add-iam-policy-binding', $ProjectId, "--member=serviceAccount:$RuntimeSa",
    '--role=roles/bigquery.jobUser', '--condition=None', '--quiet') | Out-Null

# Cloud Build pushes to the repository with its default service account, which
# in recent projects is no longer granted Editor automatically.
$buildSa = $null
try {
    $buildSa = Invoke-Cli gcloud @('builds', 'get-default-service-account', "--project=$ProjectId",
        '--format=value(serviceAccountEmail)')
} catch {
    Write-Warning 'Could not read the Cloud Build default service account; skipping its grants.'
}
if ($buildSa) {
    $buildSa = ($buildSa -replace '^projects/[^/]+/serviceAccounts/', '').Trim()
    Invoke-Cli gcloud @('artifacts', 'repositories', 'add-iam-policy-binding', $RepoName, "--location=$Region",
        "--project=$ProjectId", "--member=serviceAccount:$buildSa", '--role=roles/artifactregistry.writer') | Out-Null
    foreach ($role in @('roles/logging.logWriter', 'roles/storage.objectViewer')) {
        Invoke-Cli gcloud @('projects', 'add-iam-policy-binding', $ProjectId, "--member=serviceAccount:$buildSa",
            "--role=$role", '--condition=None', '--quiet') | Out-Null
    }
}

# ---------------------------------------------------------------------------
Write-Step 'Secrets'

function Set-SecretValue {
    # Adds a version to a secret, writing the value to gcloud's stdin as UTF-8
    # bytes with no trailing newline. A PowerShell pipe would append CRLF to the
    # value and re-encode it with the console code page.
    param([string]$Secret, [securestring]$Value)
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes([Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr))
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.Arguments = "/d /c gcloud secrets versions add $Secret --data-file=- --project=$ProjectId"
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $process = [Diagnostics.Process]::Start($psi)
    try {
        $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
        $process.StandardInput.Close()
        $process.WaitForExit()
    } finally {
        [Array]::Clear($bytes, 0, $bytes.Length)
    }
    if ($process.ExitCode -ne 0) { throw "Adding a version to secret '$Secret' failed (exit $($process.ExitCode))." }
}

foreach ($envVar in $SecretMap.Keys) {
    $entry = $SecretMap[$envVar]
    $secret = $entry.Secret
    if (-not (Test-SecretApplies -Entry $entry -Empresas $Empresas)) {
        Write-Host "  $secret skipped: $($entry.Empresa) is not in -Empresas."
        continue
    }

    if (-not (Test-Cli gcloud @('secrets', 'describe', $secret, "--project=$ProjectId"))) {
        # Replicated only in the region: the credentials stay in Brazil with the data.
        Invoke-Cli gcloud @('secrets', 'create', $secret, '--replication-policy=user-managed',
            "--locations=$Region", "--project=$ProjectId") | Out-Null
    }

    $hasValue = Test-SecretHasVersion -ProjectId $ProjectId -Secret $secret
    if ($hasValue -and -not $UpdateSecrets) {
        Write-Host "  $secret already has a value (use -UpdateSecrets to replace it)."
    } else {
        $label = if ($entry.Required) { 'required' } else { 'optional, Enter to skip' }
        $value = Read-Host -AsSecureString -Prompt "  $envVar ($label)"
        if ($value.Length -gt 0) {
            Set-SecretValue -Secret $secret -Value $value
            $hasValue = $true
        } elseif ($entry.Required -and -not $hasValue) {
            throw "$envVar is required."
        }
    }

    # Access to each secret individually, not to every secret in the project.
    if ($hasValue) {
        Invoke-Cli gcloud @('secrets', 'add-iam-policy-binding', $secret, "--member=serviceAccount:$RuntimeSa",
            '--role=roles/secretmanager.secretAccessor', "--project=$ProjectId") | Out-Null
    }
}

# ---------------------------------------------------------------------------
Write-Step 'Building and pushing the image (Cloud Build)'
$sha = 'nogit'
if (Test-Cli git @('-C', $RepoRoot, 'rev-parse', '--short', 'HEAD')) {
    $sha = (Invoke-Cli git @('-C', $RepoRoot, 'rev-parse', '--short', 'HEAD')).Trim()
}
$tag = '{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $sha
$image = '{0}:{1}' -f (Get-ImageBase -ProjectId $ProjectId -Region $Region), $tag
# .gcloudignore at the repository root keeps .env, .venv and local tooling out
# of the uploaded build context.
Invoke-Cli gcloud @('builds', 'submit', $RepoRoot, "--tag=$image", "--project=$ProjectId", "--region=$Region") | Out-Null
Write-Host "Image: $image"

if ($InfraOnly) {
    Write-Host "`n-InfraOnly: stopping before the job and the schedule. Next: .\deploy\gcp\test_sga_login.ps1 -ProjectId $ProjectId" -ForegroundColor Yellow
    return
}

# ---------------------------------------------------------------------------
Write-Step 'Cloud Run Job'
$secrets = Get-SecretEnvMapping -ProjectId $ProjectId -Empresas $Empresas
# Passed as a YAML file, not --set-env-vars: EMPRESAS holds commas, which
# gcloud's default delimiter splits, and its ^;^ alternative does not survive
# the trip to gcloud.cmd, because cmd.exe consumes the carets as escapes.
$envVars = [ordered]@{
    GCP_PROJECT                    = $ProjectId
    BQ_LOCATION                    = $Region
    BQ_RAW_DATASET                 = $RawDatasets['company']
    BQ_RAW_DATASET_GUARDIAN        = $RawDatasets['guardian']
    EMPRESAS                       = $Empresas -join ','
    RAW_TARGETS                    = 'bigquery'
    DBT_TARGET                     = 'bq'
    RUN_TIMEOUT_SECONDS            = "$RunTimeoutSeconds"
    EXTRACTION_RETRIES             = '1'
    EXTRACTION_RETRY_DELAY_SECONDS = '600'
}
# Every value is a plain identifier or number; single-quoted so YAML keeps them as strings.
foreach ($value in $envVars.Values) {
    if ($value -notmatch '^[A-Za-z0-9_.,:-]+$') { throw "Unexpected character in job env value '$value'." }
}
$envFile = Join-Path ([IO.Path]::GetTempPath()) ("sga-job-env-{0}.yaml" -f [guid]::NewGuid())
($envVars.GetEnumerator() | ForEach-Object { "$($_.Key): '$($_.Value)'" }) -join "`n" |
    Set-Content -Path $envFile -Encoding ascii

# `deploy` creates the job or updates it in place. Max retries 0: the runner
# retries each extraction itself, and a whole-job retry would re-run the
# extractions that had already landed and send a second alert.
try {
    Invoke-Cli gcloud @('run', 'jobs', 'deploy', $JobName, "--image=$image", "--region=$Region", "--project=$ProjectId",
        "--service-account=$RuntimeSa", '--tasks=1', '--max-retries=0', "--task-timeout=$TaskTimeout",
        '--cpu=2', '--memory=2Gi', "--set-secrets=$secrets", "--env-vars-file=$envFile") | Out-Null
} finally {
    Remove-Item -Path $envFile -Force -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------------------
Write-Step 'Cloud Scheduler (04:00 America/Sao_Paulo)'
# The scheduler's account may start this job and nothing else.
Invoke-Cli gcloud @('run', 'jobs', 'add-iam-policy-binding', $JobName, "--region=$Region", "--project=$ProjectId",
    "--member=serviceAccount:$SchedulerSa", '--role=roles/run.invoker') | Out-Null

$runUri = "https://run.googleapis.com/v2/projects/$ProjectId/locations/$Region/jobs/${JobName}:run"
$schedulerArgs = @($SchedulerJobName, "--location=$Region", "--project=$ProjectId",
    '--schedule=0 4 * * *', '--time-zone=America/Sao_Paulo', "--uri=$runUri", '--http-method=POST',
    "--oauth-service-account-email=$SchedulerSa", '--oauth-token-scope=https://www.googleapis.com/auth/cloud-platform',
    '--attempt-deadline=180s', '--max-retry-attempts=0')
$verb = if (Test-Cli gcloud @('scheduler', 'jobs', 'describe', $SchedulerJobName, "--location=$Region", "--project=$ProjectId")) { 'update' } else { 'create' }
Invoke-Cli gcloud (@('scheduler', 'jobs', $verb, 'http') + $schedulerArgs) | Out-Null

# ---------------------------------------------------------------------------
if ($BillingAlert -gt 0) {
    Write-Step "Budget alert (US`$ $BillingAlert / month)"
    try {
        $billing = Invoke-Cli gcloud @('billing', 'projects', 'describe', $ProjectId, '--format=value(billingAccountName)')
        $billingId = ($billing -replace '^billingAccounts/', '').Trim()
        if (-not $billingId) { throw 'The project has no billing account linked.' }
        $budgetName = "sga-pipeline-$ProjectId"
        $existing = Invoke-Cli gcloud @('billing', 'budgets', 'list', "--billing-account=$billingId",
            '--format=value(displayName)')
        if (@($existing) -contains $budgetName) {
            Write-Host "  Budget '$budgetName' already exists."
        } else {
            Invoke-Cli gcloud @('billing', 'budgets', 'create', "--billing-account=$billingId",
                "--display-name=$budgetName", "--budget-amount=$($BillingAlert)USD",
                "--filter-projects=projects/$ProjectId",
                '--threshold-rule=percent=0.5', '--threshold-rule=percent=0.9', '--threshold-rule=percent=1.0') | Out-Null
        }
    } catch {
        Write-Warning "Budget not created: $($_.Exception.Message) Create it in the console (see deploy/gcp/README.md)."
    }
}

Write-Host "`nDone. Run once by hand: gcloud run jobs execute $JobName --region=$Region --project=$ProjectId --wait" -ForegroundColor Green
