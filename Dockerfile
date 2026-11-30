FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir aiohttp==3.10.11
COPY server ./server
COPY web ./web
ENV PORT=8171 PYTHONUNBUFFERED=1
EXPOSE 8171
CMD ["python", "server/app.py"]
