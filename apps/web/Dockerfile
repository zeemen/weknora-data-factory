FROM node:22-alpine AS build

WORKDIR /app
RUN corepack enable

COPY apps/web/package.json ./
RUN pnpm install --no-frozen-lockfile

COPY apps/web ./
RUN pnpm build

FROM nginx:1.29-alpine

COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
