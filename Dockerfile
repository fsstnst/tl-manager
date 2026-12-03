FROM python:3.12-slim
WORKDIR /app
RUN useradd --system --uid 10001 --no-create-home appuser
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY --chown=appuser:appuser app.py backend.py rtc_integration.py /app/
COPY --chown=appuser:appuser public /app/public
USER appuser
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "app.py"]
