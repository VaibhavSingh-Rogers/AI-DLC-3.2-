FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-postgres.txt ./
RUN pip install --no-cache-dir -r requirements-postgres.txt
COPY app app
COPY config config
COPY stacks stacks
COPY .github .github
COPY migrations migrations
COPY alembic.ini ./
COPY scripts scripts
RUN useradd -m aidlc && mkdir -p /app/data /app/workspaces && chown -R aidlc:aidlc /app/data /app/workspaces
USER aidlc
EXPOSE 8000
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1"]
