FROM node:22-alpine AS build

WORKDIR /app
# Install exactly what the lockfile pins, as CI and the root Dockerfile do; a fresh resolve
# can pick up new upstream releases (and has failed inside npm itself)
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 3000
CMD ["nginx", "-g", "daemon off;"]
