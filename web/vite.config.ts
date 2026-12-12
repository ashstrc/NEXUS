import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const readRoute = /^\/api\/(?:readyz|v1\/(?:workflows(?:\/[0-9a-f-]{36}(?:\/versions(?:\/[0-9]{1,10})?)?)?|(?:runs|distributed-runs)(?:\/[0-9a-f-]{36})?))(?:\?.*)?$/;

export default defineConfig({
  plugins: [
    react(),
    {
      name: "nexus-read-only-proxy",
      configureServer(server) {
        server.middlewares.use((request, response, next) => {
          if (request.url?.startsWith("/api/")) {
            if (!readRoute.test(request.url)) {
              response.writeHead(404).end();
              return;
            }
            if (request.method !== "GET" && request.method !== "HEAD") {
              response.writeHead(403).end();
              return;
            }
          }
          next();
        });
      },
    },
  ],
  server: {
    host: "127.0.0.1",
    port: 3001,
    cors: false,
    proxy: {
      [readRoute.source]: {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        rewrite: (path) => path.slice("/api".length),
      },
    },
  },
});
