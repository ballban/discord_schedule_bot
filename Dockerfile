FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install runtime dependencies before copying source for better layer caching.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Ensure persistent mount points exist inside the image.
RUN mkdir -p /app/data /app/credentials

COPY VERSION .
COPY main.py .
COPY src ./src

# Inject CI commit/build metadata after code copy so dependency layers stay cached.
ARG BOT_COMMIT_SHA=unknown
ARG BOT_BUILD_TIME=unknown
ENV BOT_COMMIT_SHA=${BOT_COMMIT_SHA} \
    BOT_BUILD_TIME=${BOT_BUILD_TIME}

CMD ["python", "main.py"]
