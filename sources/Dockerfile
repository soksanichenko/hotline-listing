FROM python:3.12-slim

WORKDIR /app

COPY src/requirements.txt .
# pip is left unpinned on purpose: always take the latest security fixes.
# hadolint ignore=DL3013
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY templates/ templates/
COPY static/ static/
COPY alembic.ini entrypoint.sh ./

RUN chmod +x entrypoint.sh

# Numeric so the Ansible role can give the mounted config.yaml to this user.
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid 10001 --no-create-home app
USER 10001

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

EXPOSE 8999

ENTRYPOINT ["./entrypoint.sh"]
