# Mealie MCP Server
# FastMCP-based Model Context Protocol server for Mealie integration

FROM python:3.12-slim

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY src/ ./src/

# MCP servers communicate via stdin/stdout, no port needed
# Environment variables MEALIE_URL and MEALIE_API_TOKEN must be provided at runtime

# Healthy only when Mealie answers and accepts MEALIE_API_TOKEN.
# MCP_TRANSPORT=http: probes GET http://127.0.0.1:${MCP_PORT:-8932}/health
# stdio: runs the same checks in-process (no HTTP server to probe).
HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
  CMD ["python", "-m", "src.health"]

ENTRYPOINT ["python", "-m", "src.server"]
