import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 画面は外部の資材に依存させない．成果物（dist）はバックエンドが同じPC内でだけ配信する．
export default defineConfig({
  plugins: [react()],
  // 数年前のブラウザでも動くように，出力する構文を古めに合わせる．
  build: {
    outDir: "dist", sourcemap: false, assetsInlineLimit: 0,
    target: ["es2020", "chrome87", "safari14", "firefox78"],
  },
  server: {
    host: "127.0.0.1",
    proxy: { "/api": "http://127.0.0.1:8765", "/media": "http://127.0.0.1:8765" },
  },
});
