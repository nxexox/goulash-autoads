# Direct simulator alone: `docker compose --profile sim up direct-sim` (docs/SIMULATOR.md)
FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "httpx>=0.27" "pymorphy3>=2" pymorphy3-dicts-ru
COPY simulator /app/simulator
EXPOSE 8765
CMD ["python", "-m", "simulator", "--port", "8765"]
