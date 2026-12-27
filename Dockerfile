FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
# Exact versions with hashes, so the image CI tested is the image every later build gets. The first lines of the
# file give the command that refreshes it.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-deps . && cp src/gauge/server/dashboard.py /app/dashboard.py && cp -r src/gauge/server/static /app/static \
 && python -m gauge.server.page_head \
 && useradd --create-home --uid 10001 gauge && mkdir /data && chown gauge /data
COPY examples ./examples
COPY .streamlit ./.streamlit
USER gauge
EXPOSE 8000 8501
CMD ["uvicorn", "gauge.server.api:app", "--host", "0.0.0.0", "--port", "8000"]
