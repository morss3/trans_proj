FROM python:3.12-slim

WORKDIR /app

# CPU-версия torch весит сильно меньше обычной; без неё образ раздувается на гигабайты
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Запускает ботов (main.py из архива Аники). Скрипты запускаются так:
#   docker compose run --rm app python seed_qdrant.py
CMD ["python", "main.py"]
