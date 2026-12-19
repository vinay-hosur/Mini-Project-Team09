FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir pip==26.2 && python -m pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8002 9002

CMD ["uvicorn", "nodes.node2.worker:app", "--host", "0.0.0.0", "--port", "8002"]
