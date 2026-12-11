# Stage 1: 使用 Node 构建 Vue 3 静态产物
FROM node:22-alpine AS builder

WORKDIR /web

COPY package.json package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY . .
RUN npm run build

# Stage 2: 仅将 dist 静态文件拷贝进轻量 Nginx 镜像
FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /web/dist /usr/share/nginx/html

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
