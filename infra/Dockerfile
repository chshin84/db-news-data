# DB-news-data 이미지 — 홈 PC 로컬 실행·테스트용.
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src/ ./src/
# [dev]=pytest. [gcp]=google-cloud-firestore(뉴스 pull 런타임). 테스트는 gcp 불요(lazy import + fake).
RUN pip install --upgrade pip && pip install -e ".[dev]"
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["pytest", "-q"]
