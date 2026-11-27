FROM node:20-alpine as deps
ARG NODE_OPTIONS
ENV NODE_OPTIONS=${NODE_OPTIONS}

WORKDIR /app

# Copy only package files for better caching
COPY ./js-packages/talk-to/package.json ./js-packages/talk-to/yarn.lock* ./js-packages/talk-to/
WORKDIR /app/js-packages/talk-to
RUN yarn config set registry https://registry.npmjs.org/ && \
    yarn install --frozen-lockfile --network-timeout 600000

# Stage 2 - Build
FROM node:20-alpine as builder
ARG NODE_OPTIONS
ENV NODE_OPTIONS=${NODE_OPTIONS}

WORKDIR /app/js-packages/talk-to

# Copy dependencies from deps stage
COPY --from=deps /app/js-packages/talk-to/node_modules ./node_modules

# Copy source code
COPY ./js-packages/talk-to .

# Build
# CI=false prevents warnings (like outdated babel plugins) from being treated as errors
# DISABLE_NEW_JSX_TRANSFORM=true fixes compatibility issues with older craco/babel configurations

RUN CI=false NODE_ENV=production yarn build

# Stage 3 - Production
# Name the nginx version: stable-alpine3.x tags freeze when nginx moves Alpine.
FROM nginx:1.30.7-alpine3.24-slim@sha256:8c950211a641ec5b23f265450517001f6bcca533666120ebe36cb4cff3d00a55
RUN apk upgrade --no-cache
RUN mkdir -p /usr/share/nginx/html/chat/
COPY --from=builder /app/js-packages/talk-to/build /usr/share/nginx/html/chat/
RUN rm /docker-entrypoint.d/10-listen-on-ipv6-by-default.sh \
    && rm -f /etc/nginx/conf.d/default.conf \
    && sed -i 's|/run/nginx.pid|/tmp/nginx.pid|' /etc/nginx/nginx.conf \
    && mkdir -p /var/run \
                /var/cache/nginx/client_temp \
                /var/cache/nginx/proxy_temp \
                /var/cache/nginx/fastcgi_temp \
                /var/cache/nginx/uwsgi_temp \
                /var/cache/nginx/scgi_temp \
    && chown -R 1001:0 /var/cache/nginx /etc/nginx/conf.d /usr/share/nginx/html \
    && chmod -R g+rwX /var/cache/nginx /etc/nginx/conf.d /usr/share/nginx/html
COPY ./js-packages/talk-to/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 8080
USER 1001
# The slim nginx base declares /docker-entrypoint.sh but does not ship it.
ENTRYPOINT []
CMD ["nginx", "-g", "daemon off;"]
