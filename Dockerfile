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

COPY main.py .
COPY src ./src

CMD ["python", "main.py"]
