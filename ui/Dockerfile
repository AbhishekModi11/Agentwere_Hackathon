FROM node:22-alpine AS build
WORKDIR /dashboard
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html postcss.config.js tsconfig.json vite.config.ts ./
COPY src ./src
RUN npm run build

FROM scratch
COPY --from=build /dashboard/dist/ /
