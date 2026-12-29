FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
ARG PIP_INDEX_URL
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home checkin \
    && mkdir -p /app/data && chown checkin:checkin /app/data
COPY --chown=checkin:checkin backend backend
COPY --chown=checkin:checkin signers signers
ARG CHECKIN_BUILD_VERSION
ENV CHECKIN_BUILD_VERSION=$CHECKIN_BUILD_VERSION
USER checkin
CMD ["python", "-m", "backend.web.server"]
