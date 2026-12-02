FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Moscow \
    UV_PROJECT_ENVIRONMENT=/opt/venv PATH=/opt/venv/bin:$PATH

# Node.js + Claude Code CLI (headless, authorised by CLAUDE_CODE_OAUTH_TOKEN)
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates gnupg tzdata \
 && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
 && apt-get install -y --no-install-recommends nodejs \
 && npm install -g @anthropic-ai/claude-code \
 && apt-get purge -y gnupg && rm -rf /var/lib/apt/lists/* /root/.npm

COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .

RUN useradd -m repricer && chown -R repricer /app
USER repricer
# Service role is chosen by start command: worker or bot (see railway.*.json)
CMD ["python", "-m", "app.worker"]
