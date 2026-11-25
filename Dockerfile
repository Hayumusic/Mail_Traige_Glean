FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home mailbuddy
COPY app.py contract.py store.py seed.py configuration_workbook.py maintenance.py ./
COPY migrations/ migrations/
COPY static/ static/
COPY templates/ templates/
USER 10001
EXPOSE 8080
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8080","--no-access-log"]
