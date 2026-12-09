# 玄圃官方/测试插件市场静态镜像：只从白名单临时上下文打包，绝不包含签名私钥。
FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/nginx.conf
COPY --chown=101:101 site/ /srv/market/

RUN mkdir -p /tmp/nginx-client /tmp/nginx-proxy /tmp/nginx-fastcgi /tmp/nginx-uwsgi /tmp/nginx-scgi \
    && chown -R 101:101 /tmp/nginx-* /srv/market

USER 101:101
EXPOSE 8080

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1

CMD ["nginx", "-g", "daemon off;"]
