FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY api/ ./api/

# Ensure data dir exists for SQLite
RUN mkdir -p /app/data

ENV DATABASE_URL=sqlite:///./data/catalyst.db

EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
