FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && install -d -o 65534 -g 65534 -m 0700 /srv/data
COPY app/ app/
USER 65534:65534
EXPOSE 8000
CMD ["uvicorn", "app.portrait:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
