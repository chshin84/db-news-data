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
        ▼
   다운스트림 분석 (이 레포 밖 — DuckDB를 읽어 뉴스맵·팩터·백테스트)
```

**경계**: 이 레포는 **수집·적재까지**다. 분석·전략·백테스트는 이 DuckDB를 읽는 별도 코드가 한다.

## 저장소 — DuckDB

파일 하나(`data/store.duckdb`), 무설치, 단일 writer. 컬럼너·OLAP라 팩터 시계열·백테스트 집계에 최적이고
뉴스 텍스트·임베딩(`FLOAT[768]`)도 품는다. 컬렉션=테이블, 문서=행. FMP/뉴스 스키마를 JSON으로 그대로
보존한다(비파괴 — 다운스트림이 `json_extract`로 뽑는다). **TTL 없음 — 집 DB는 영구 보관**(클라우드 버퍼와 다름).

## 실행 (계획)

```bash
cp .env.example .env      # FMP_API_KEY + 클라우드 Firestore 접근(ADC: gcloud auth application-default login, 또는 FIRESTORE_ACCESS_TOKEN)
python -m dbnews.entrypoints.run_daily     # 뉴스 pull + FMP 수집 1회 (홈 PC 스케줄러가 1일 1회 호출)
```

## 상태

- [x] 레포 스캐폴딩 + DuckDB 스토어 + 아키텍처 문서
- [x] news_sync (클라우드 Firestore → DuckDB, 증분 워터마크) — 스모크 검증
- [x] FMP factors·prices 수집기 이식(스토어만 DuckDB로) — 스모크 검증(13,634행/10종목)
- [x] run_daily 오케스트레이션 (뉴스 pull + factors + prices, 단계 격리)
- [ ] 홈 PC 작업 스케줄러 등록(1일 1회) — 사용자 몫
- [~] newsstore(클라우드)에서 factors·prices 제거(뉴스 전용화) — 진행 중
