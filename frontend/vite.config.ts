import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Relative base so the built SPA works at / and under /triage/.
export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
  server: {
    host: "127.0.0.1",
    port: 8771,
    proxy: {
      "/api": "http://127.0.0.1:8770",
    },
  },
});
