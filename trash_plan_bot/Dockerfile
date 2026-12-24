FROM python:3.13-alpine

RUN apk add --no-cache tzdata nodejs npm

COPY whatsapp /whatsapp
RUN cd /whatsapp && npm ci --omit=dev --ignore-scripts && npm cache clean --force

COPY app /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

ARG BUILD_VERSION
ARG BUILD_ARCH
LABEL io.hass.version="${BUILD_VERSION}" io.hass.type="app" io.hass.arch="${BUILD_ARCH}"

CMD ["python", "/app/main.py"]
