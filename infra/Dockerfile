# DB-news-data 이미지 — 홈 PC 로컬 실행·테스트용.
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src/ ./src/
# [dev]=pytest. [gcp]=google-cloud-firestore(news_sync 런타임). 한 이미지로 test·수집 모두 커버.
RUN pip install --upgrade pip && pip install -e ".[dev,gcp]"
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["pytest", "-q"]
