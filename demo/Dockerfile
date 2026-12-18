# Demo shop: practice target for the QA agent (standard library only).
FROM python:3.13-slim-trixie
COPY demo/shop.py /app/shop.py
USER nobody
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["python", "/app/shop.py"]
