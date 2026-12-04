# Wanderlost: one small image, standard library Python only.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8420

WORKDIR /app
COPY wanderlost ./wanderlost
RUN chmod -R a+rX /app \
 && useradd --system --uid 10001 --no-create-home wanderlost \
 && mkdir -p /data && chown wanderlost /data

USER wanderlost
VOLUME ["/data"]
EXPOSE 8420

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/static/app.css' % os.environ.get('PORT', '8420'), timeout=4)"

CMD ["python", "-m", "wanderlost"]
