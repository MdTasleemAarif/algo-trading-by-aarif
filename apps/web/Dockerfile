FROM node:22-slim AS build
WORKDIR /app
ARG CORE_API_URL=http://api:3001
ENV CORE_API_URL=$CORE_API_URL NEXT_TELEMETRY_DISABLED=1
COPY package.json package-lock.json tsconfig.json next-env.d.ts next.config.ts ./
RUN npm ci
COPY app ./app
RUN npm run build
FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
USER node
EXPOSE 3000
CMD ["node", "server.js"]
