FROM python:3.12-slim

WORKDIR /app

# Copy everything first (source needed for editable install)
COPY . .

# Install Python dependencies
RUN pip install --no-cache-dir -e .

# Data volume for SQLite, Vespa state, vault
VOLUME /app/data

ENTRYPOINT ["python", "-m", "todero"]
