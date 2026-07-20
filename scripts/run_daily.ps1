# dbnews 일일 수집 — Windows 작업 스케줄러가 1일 1회 호출한다.
# 전제: Docker Desktop이 떠 있어야 한다(홈 PC는 상시 로그인·상시 가동). news_sync는 ADC 인증 필요
# (gcloud auth application-default login 한 번). ADC 없으면 news_sync만 fail-soft로 건너뛰고 나머지는 돈다.
$ErrorActionPreference = "Continue"
$proj = "D:\projects\DB-news-data"
Set-Location $proj
$logdir = Join-Path $proj "logs"
if (-not (Test-Path $logdir)) { New-Item -ItemType Directory -Force $logdir | Out-Null }
$log = Join-Path $logdir ("daily-{0}.log" -f (Get-Date -Format 'yyyyMMdd'))
"=== {0} run_daily 시작 ===" -f (Get-Date -Format 'u') | Add-Content $log
docker compose run --rm daily *>> $log
"=== {0} run_daily 종료 rc={1} ===" -f (Get-Date -Format 'u'), $LASTEXITCODE | Add-Content $log
