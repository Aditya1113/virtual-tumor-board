FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .

COPY tumorboard.yaml tumorboard.demo.yaml ./
COPY agent_config.yaml ./
COPY prompts ./prompts 2>/dev/null || true

# AGENT_KEY selects which board member this container runs.
# TUMORBOARD_CONFIG selects the profile (default = cost-saver tumorboard.yaml;
# set to /app/tumorboard.demo.yaml for the full-Opus demo).
ENV TUMORBOARD_CONFIG=/app/tumorboard.yaml
CMD ["python", "-m", "tumorboard.orchestration.agent_main"]
