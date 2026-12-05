import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 画面は外部の資材に依存させない．成果物（dist）はバックエンドが同じPC内でだけ配信する．
export default defineConfig({
  plugins: [react()],
  build: { outDir: "dist", sourcemap: false, assetsInlineLimit: 0 },
  server: {
    host: "127.0.0.1",
    proxy: { "/api": "http://127.0.0.1:8765", "/media": "http://127.0.0.1:8765" },
  },
});
