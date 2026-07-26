# dbnews 일일 수집 — Windows 작업 스케줄러가 1일 1회 호출한다.
# 전제: Docker Desktop이 떠 있어야 한다(홈 PC는 상시 로그인·상시 가동). news_sync는 ADC 인증 필요
# (gcloud auth application-default login 한 번). ADC 없으면 news_sync만 fail-soft로 건너뛰고 나머지는 돈다.
#
# 이 래퍼는 컨테이너의 종료 코드를 그대로 전파한다 — run_daily는 한 단계라도 실패하면 1로 끝나고(단계
# 격리는 유지), 그 값이 작업 스케줄러의 '마지막 실행 결과'에 드러나야 무인 배치에서 실패를 알아챈다.
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [Text.Encoding]::UTF8   # 컨테이너가 UTF-8로 내는 한글이 깨지지 않게
$proj = "D:\projects\DB-news-data"
Set-Location $proj
$logdir = Join-Path $proj "logs"
if (-not (Test-Path $logdir)) { New-Item -ItemType Directory -Force $logdir | Out-Null }
$log = Join-Path $logdir ("daily-{0}.log" -f (Get-Date -Format 'yyyyMMdd'))
# 로그는 UTF-8 한 가지로 통일한다(헤더와 컨테이너 출력이 다른 인코딩으로 섞이면 grep이 안 된다).
"=== {0} run_daily 시작 ===" -f (Get-Date -Format 'u') | Add-Content $log -Encoding utf8
docker compose run --rm daily 2>&1 | Add-Content $log -Encoding utf8
$rc = $LASTEXITCODE                                  # Add-Content 등이 덮어쓰기 전에 붙잡는다
"=== {0} run_daily 종료 rc={1} ===" -f (Get-Date -Format 'u'), $rc | Add-Content $log -Encoding utf8
exit $rc
