FROM python:3.13-slim
WORKDIR /app
COPY server.py /app/server.py
USER 65534:65534
EXPOSE 8080
CMD ["python", "-u", "/app/server.py"]
