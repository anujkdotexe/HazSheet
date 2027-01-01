# Builds the web app, then serves it with the API. Set the public mode variables listed in README.md.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY agent_core/ agent_core/
COPY app/ app/
COPY sds_core/ sds_core/
COPY reference/ reference/
RUN pip install --no-cache-dir uv && uv pip install --system --no-cache -r pyproject.toml --extra app
COPY --from=web /web/dist web/dist
RUN useradd --create-home hazsheet && mkdir -p data && chown hazsheet data
USER hazsheet
CMD ["python", "-m", "app.api", "--host", "0.0.0.0"]
