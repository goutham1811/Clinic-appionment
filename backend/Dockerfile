# Build from the repository root (the backend imports the assistant package at startup):
#   docker build -f backend/Dockerfile -t clinic-backend .
FROM python:3.12-slim

WORKDIR /app
COPY assistant ./assistant
COPY backend/pyproject.toml ./
COPY backend/app ./app
COPY backend/seed ./seed
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./
RUN pip install --no-cache-dir ./assistant . && rm -rf /app/assistant/build

RUN useradd --create-home clinic
USER clinic

EXPOSE 8000
CMD ["uvicorn", "app.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000"]
