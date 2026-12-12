FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# yt-dlp needs a JavaScript runtime for YouTube's nsig challenges ("only deno is
# enabled by default"); without it some formats are missing and extraction of many
# videos fails. deno is a single static binary.
RUN curl -fsSL https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
        -o /tmp/deno.zip && \
    unzip -q /tmp/deno.zip -d /usr/local/bin && \
    rm /tmp/deno.zip && \
    deno --version

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the entire application structure
COPY . .

# ENTRYPOINT / CMD should execute run.py
CMD ["python", "run.py"]