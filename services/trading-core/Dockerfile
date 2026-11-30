FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --system --uid 10001 trader && mkdir -p /app/data && chown trader /app/data
COPY app ./app
COPY migrations ./migrations
RUN find app migrations -type d -exec chmod 0755 {} + \
    && find app migrations -type f -exec chmod 0644 {} + \
    && python -m compileall -q -f app
USER trader
RUN python -c "import app.cli; import app.platform.migrations"
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
