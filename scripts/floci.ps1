<#
.SYNOPSIS
    Run Terraform against the local floci-az emulator instead of real Azure.

.DESCRIPTION
    Starts floci-az (docker compose profile "floci") if needed, then runs
    terraform/floci/run.sh in a throwaway hashicorp/terraform container that
    shares the emulator's network. The emulator CA, data-plane host names and
    port 443 exist only inside that container; nothing on this machine changes.

    Only terraform/*.tf and terraform/floci/floci.tfvars are copied into a
    staging directory and mounted, so the real terraform.tfvars and
    terraform.tfstate never enter the container. Floci state is kept in
    terraform/floci/terraform.tfstate.

.EXAMPLE
    .\scripts\floci.ps1 plan
    .\scripts\floci.ps1 apply -auto-approve
    .\scripts\floci.ps1 destroy -auto-approve
#>
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$Command,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$compose = Join-Path $root "docker\docker-compose.yml"
$tfDir = Join-Path $root "terraform"
$flociDir = Join-Path $tfDir "floci"

$running = docker ps --filter "name=^voronode-floci-az$" --format "{{.Names}}"
if (-not $running) {
    $savedNeo4jPassword = $env:NEO4J_PASSWORD
    if (-not $env:NEO4J_PASSWORD) {
        $env:NEO4J_PASSWORD = "unused-by-floci"
    }
    docker compose -f $compose --profile floci up -d floci-az
    $env:NEO4J_PASSWORD = $savedNeo4jPassword
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Could not start floci-az (docker compose exit $LASTEXITCODE). Is Docker running?"
        exit 1
    }
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            Invoke-WebRequest -UseBasicParsing "http://localhost:4577/_floci/tls-cert" | Out-Null
            $ready = $true
            break
        } catch {
            Start-Sleep -Seconds 2
        }
    }
    if (-not $ready) {
        Write-Error "floci-az did not become ready on http://localhost:4577 within 60s. See: docker logs voronode-floci-az"
        exit 1
    }
}

docker image inspect hashicorp/terraform:1.14 *> $null
if ($LASTEXITCODE -ne 0) { docker pull -q hashicorp/terraform:1.14 | Out-Null }

$staging = Join-Path ([IO.Path]::GetTempPath()) ("voronode-floci-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $staging | Out-Null
try {
    Copy-Item (Join-Path $tfDir "*.tf") $staging
    Copy-Item (Join-Path $flociDir "floci.tfvars") $staging
    Copy-Item (Join-Path $flociDir "run.sh") $staging

    $src = $staging -replace "\\", "/"
    $state = $flociDir -replace "\\", "/"

    docker run --rm `
        --network container:voronode-floci-az `
        -v "${src}:/src:ro" `
        -v "${state}:/state" `
        --entrypoint sh `
        hashicorp/terraform:1.14 /src/run.sh $Command @Rest
    $code = $LASTEXITCODE
} finally {
    Remove-Item -Recurse -Force $staging -ErrorAction SilentlyContinue
}
exit $code
