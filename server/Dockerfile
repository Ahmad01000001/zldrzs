# ZLDRZS dashboard server — Python (stdlib + paho-mqtt + sqlite3).
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir paho-mqtt
COPY zldrzs-server.py dashboard.html ./
# The server reads its broker / ports / DB path from the environment
# (ZLDRZS_BROKER_HOST, ZLDRZS_BROKER_PORT, ZLDRZS_HTTP_PORT,
#  ZLDRZS_DB_PATH, ZLDRZS_LOG_PATH) — see docker-compose.yml.
EXPOSE 8080
VOLUME ["/app/data"]
CMD ["python3", "zldrzs-server.py"]
