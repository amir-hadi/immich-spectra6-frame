FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && install -d -o 65534 -g 65534 -m 0700 /srv/data
COPY app/ app/
USER 65534:65534
EXPOSE 8000
# An unauthenticated probe must never trigger photo selection or download.
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import http.client as h, sys; c = h.HTTPConnection('127.0.0.1', 8000, timeout=3); c.request('GET', '/v1/frame'); sys.exit(c.getresponse().status != 401)"]
CMD ["uvicorn", "app.portrait:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
