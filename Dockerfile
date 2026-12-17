FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-faces.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-faces.txt
COPY . .
ENV DEBUG=0
RUN python manage.py collectstatic --noinput
# One worker + threads: the background face/duplicate jobs run inside the web process.
CMD ["sh", "-c", "python manage.py migrate && gunicorn config.wsgi -b 0.0.0.0:${PORT:-8000} --workers 1 --threads 8 --timeout 120"]
