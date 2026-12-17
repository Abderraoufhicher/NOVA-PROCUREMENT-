FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
# Schema changes are applied explicitly by deploy/install.sh and deploy/upgrade.sh.
# Keep container startup side-effect-free so replicas/restarts never race migrations.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
