# Single-service production image (Render free tier):
# Node stage builds the React frontend; Python stage serves Django API +
# built SPA from the same origin via gunicorn + WhiteNoise.
FROM node:20-alpine AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
ENV VITE_BASE_PATH=/static/
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    DJANGO_DEBUG=0 PORT=8000
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY extraction ./extraction
COPY ai_service ./ai_service
COPY backend ./backend
COPY --from=frontend /build/dist ./frontend/dist
COPY entrypoint.sh .
RUN chmod +x entrypoint.sh \
    && DJANGO_SECRET_KEY=build-time-collectstatic-only \
       python backend/manage.py collectstatic --noinput
EXPOSE 8000
ENTRYPOINT ["./entrypoint.sh"]
