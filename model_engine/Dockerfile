FROM python:3.10-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    TOWA_MODEL_CACHE_DIR=/cache/models \
    HOME=/cache/models \
    XDG_CACHE_HOME=/cache/models \
    TORCH_HOME=/cache/models/torch \
    HF_HOME=/cache/models/huggingface \
    TRANSFORMERS_CACHE=/cache/models/huggingface/transformers

WORKDIR /app/model_engine

RUN mkdir -p \
    /workspace \
    /artifacts \
    /cache \
    /cache/models \
    /cache/models/torch \
    /cache/models/huggingface \
    /cache/models/huggingface/transformers

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libgl1 \
        libglib2.0-0 \
        libsm6 \
        libxext6 \
        libxrender1 \
        patchelf \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-base.txt requirements-craft.txt requirements-api.txt ./

RUN python3 -m pip install --no-cache-dir -r requirements-api.txt -r requirements-craft.txt
RUN torch_cpu_so=/usr/local/lib/python3.10/site-packages/torch/lib/libtorch_cpu.so \
    && patchelf --print-execstack "$torch_cpu_so" \
    && patchelf --clear-execstack "$torch_cpu_so" \
    && patchelf --print-execstack "$torch_cpu_so" | grep -qx "execstack: -" \
    && python3 -c "import torch; print(torch.__version__)" \
    && python3 -c "from craft_text_detector import Craft; print('craft import ok')"

COPY . /app/model_engine

FROM runtime AS inference
WORKDIR /app
CMD ["python3", "-m", "unittest", "discover", "-s", "/app/model_engine/tests", "-v"]

FROM runtime AS api
EXPOSE 8100

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8100"]

# Keep the default test target independent of the Python 3.10 detector stack.
FROM python:3.11-slim AS test
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app
WORKDIR /app
COPY requirements-base.txt requirements-api.txt ./model_engine/
RUN python3 -m pip install --no-cache-dir -r model_engine/requirements-api.txt "numpy<2" opencv-python-headless==4.7.0.72 httpx
COPY . ./model_engine
CMD ["python3", "-m", "unittest", "discover", "-s", "model_engine/tests", "-v"]
