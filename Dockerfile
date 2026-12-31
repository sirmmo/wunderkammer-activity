# wunderkammer-activity: the Discord Activity's token exchange, call rooms and image proxy.
# Only the standard library: nothing to install.
FROM python:3.12-slim
RUN useradd --system --uid 10001 wk
WORKDIR /app
COPY server.py /app/server.py
USER wk
ENV PYTHONUNBUFFERED=1 WK_ADDR=0.0.0.0:8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=2)"
CMD ["python", "/app/server.py"]
