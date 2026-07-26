# DB-news-data

홈 PC(상시 가동)에서 도는 **로컬 데이터 허브**다. 클라우드에서 뉴스를 당겨오고 FMP 시장데이터를 직접
수집해 **DuckDB(영구 보관)**에 쌓는다. 다운스트림 분석(뉴스맵·PIT 팩터·백테스트)의 단일 데이터 원천이다.

## 왜 이 레포가 별도인가

비용과 역할 때문이다. 클라우드(newsstore)는 **뉴스 수집만** 한다 — 뉴스는 반나절만 놓쳐도 정보가 소실되니
상시 가동이 필요하다(60일 버퍼). 반면 **FMP 시장데이터**는 하루이틀 놓쳐도 backfill이 되고, 전체 이력을
매일 Firestore에 dedup-read하면 read 비용이 폭발한다(월 ~$22). 그래서 FMP는 **집 PC에서 로컬 DB로 직접**
수집한다 — 클라우드 Firestore를 안 거치니 비용이 0이고, 집 PC는 어차피 상시 켜둔다.

## 아키텍처

```
클라우드 newsstore (상시)  ─ 모든 뉴스만 수집(RSS·API: FMP뉴스·네이버 등) → Firestore (60일 버퍼)
        │  로컬이 매일 pull
        ▼
DB-news-data (홈 PC, 1일 1회)
   ① news_sync   : 클라우드 Firestore 뉴스·벡터 → DuckDB
   ② fmp_factors : FMP 펀더멘털·컨센서스·EOD·유니버스 → DuckDB
   ③ fmp_prices  : FMP 가격 바 → DuckDB
   ④ market_pe   : FMP 섹터·산업 P/E 스냅샷 → DuckDB
        ▼
   다운스트림 분석 (이 레포 밖 — DuckDB를 읽어 뉴스맵·팩터·백테스트)
```

**경계**: 이 레포는 **수집·적재까지**다. 분석·전략·백테스트는 이 DuckDB를 읽는 별도 코드가 한다.

**수집 범위**: 팩터·유니버스는 `config/factors.yaml`, 가격 심볼은 `config/prices.yaml`이 SSOT다(구체적
값은 그 파일을 본다). 단계 구성은 `entrypoints/run_daily.py`의 `STEPS`가 SSOT다.

**소비자에게**: 수집 대상·테이블·문서 id 규약이 바뀐 이력은 [`docs/collection-changelog.md`](docs/collection-changelog.md)에
남긴다. 신호 변화가 세상의 변화인지 수집 구성의 변화인지 가르려면 그 파일을 먼저 보라.

## 저장소 — DuckDB

파일 하나(`data/store.duckdb`), 무설치, 단일 writer. 컬럼너·OLAP라 팩터 시계열·백테스트 집계에 최적이고
뉴스 텍스트·임베딩(768차원 벡터)도 품는다. 컬렉션=테이블, 문서=행. FMP/뉴스 스키마를 JSON으로 그대로
보존한다(비파괴 — 다운스트림이 `json_extract`로 뽑는다). **TTL 없음 — 집 DB는 영구 보관**(클라우드 버퍼와 다름).

## 실행

Docker로 돈다(로컬 python 설치 불요 — 의존성은 이미지 안에 있다).

```bash
cp .env.example .env                     # FMP_API_KEY 등을 채운다
gcloud auth application-default login    # news_sync용 ADC. 한 번만 하면 된다
docker compose run --rm daily            # 수동 1회 수집(뉴스 pull + FMP 전 단계)
docker compose run --rm peek             # 적재 현황 확인(테이블별 행 수)
```

상시 운영은 Windows 작업 스케줄러가 `scripts/run_daily.ps1`을 1일 1회 호출하는 구조다. 그 래퍼가
`docker compose run --rm daily`를 돌리고 로그를 `logs/daily-YYYYMMDD.log`에 남기며, 한 단계라도
실패하면 종료 코드로 알린다(스케줄러의 '마지막 실행 결과'로 드러난다).

그 밖의 부분 실행(단계별 수집·테스트)은 `docker-compose.yml`의 서비스 목록을 보라.
