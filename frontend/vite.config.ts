import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { fileURLToPath, URL } from 'node:url';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    proxy: {
      '/chat': 'http://127.0.0.1:8000',
      '/coding': 'http://127.0.0.1:8000',
      '/search': 'http://127.0.0.1:8000',
      '/documents': 'http://127.0.0.1:8000',
      '/ppt': 'http://127.0.0.1:8000',
      '/auto': 'http://127.0.0.1:8000',
      '/billing': 'http://127.0.0.1:8000',
    },
  },
})