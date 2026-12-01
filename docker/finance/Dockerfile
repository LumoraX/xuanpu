FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 finance && useradd --uid 10001 --gid 10001 --create-home finance \
    && mkdir -p /var/lib/finance/originals && chown -R finance:finance /var/lib/finance
COPY requirements.txt /build/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /build/requirements.txt
# 依赖清单与四个轮子（根 xuanpu、taifeng*）均由 build_image.py 生成；依赖已含 s3 额外项
COPY wheels/ /build/wheels/
RUN pip install --no-cache-dir --no-deps /build/wheels/*.whl \
    && pip check && rm -rf /build
USER 10001:10001
WORKDIR /home/finance
EXPOSE 8443
ENTRYPOINT ["xuanpu-finance"]
CMD ["--config", "/run/finance/config.yaml"]
