# Fargate ETL image: compacts raw Bedrock invocation-log JSON into partitioned Parquet and
# generates compliance reports. Long-running/batch work that doesn't fit Lambda's limits.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY etl.py .

# The ECS task definition supplies RAW_LOG_BUCKET / CURATED_BUCKET via environment.
ENTRYPOINT ["python", "etl.py"]
