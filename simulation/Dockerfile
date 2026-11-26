FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY realistic_sim.py ./

CMD ["python", "-u", "realistic_sim.py"]
