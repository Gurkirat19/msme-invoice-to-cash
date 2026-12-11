import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ command }) => ({
  // Vercel serves at /; single-service Docker sets VITE_BASE_PATH=/static/
  // so Django/WhiteNoise can serve the build. Dev always at /.
  base: command === 'build' ? (process.env.VITE_BASE_PATH || '/') : '/',
  plugins: [react()],
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
  build: { chunkSizeWarningLimit: 1200 },
}));
