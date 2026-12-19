FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir pip==26.2 && python -m pip install --no-cache-dir -r requirements.txt

# Copy application files and tasks
COPY . .

EXPOSE 8001 9001

CMD ["uvicorn", "nodes.node1.worker:app", "--host", "0.0.0.0", "--port", "8001"]
