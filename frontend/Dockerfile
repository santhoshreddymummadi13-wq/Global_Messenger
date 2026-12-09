FROM nginx:stable-alpine

ENV NGINX_ENVSUBST_OUTPUT_DIR=/usr/share/nginx/html \
    FRONTEND_API_BASE_URL=http://localhost:8000 \
    FRONTEND_WEBSOCKET_BASE_URL=ws://localhost:8000

COPY frontend/index.html frontend/*.js frontend/*.css /usr/share/nginx/html/
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY frontend/runtime-config.template.js /etc/nginx/templates/runtime-config.js.template

EXPOSE 80
