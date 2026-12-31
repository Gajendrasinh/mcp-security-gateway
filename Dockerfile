FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --create-home --uid 10001 gateway \
    && mkdir /config && chown gateway /config
USER gateway
WORKDIR /config
EXPOSE 8080
ENTRYPOINT ["mcp-gateway"]
CMD ["serve", "-c", "/config/gateway.yaml"]
