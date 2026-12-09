import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 3001,
    proxy: {
      "^/api/readyz$": {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        rewrite: () => "/readyz",
      },
    },
  },
});
