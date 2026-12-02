FROM python:3.12-slim
WORKDIR /app
RUN useradd --system --uid 10001 --no-create-home appuser
COPY --chown=appuser:appuser app.py /app/app.py
COPY --chown=appuser:appuser public /app/public
USER appuser
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "app.py"]
