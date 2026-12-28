FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && mkdir /data && chown 10001:10001 /data
COPY main.py storage.py ./
COPY static/index.html static/
ENV CHATROOM_DB=/data/chatroom.db PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 19999
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "19999"]
