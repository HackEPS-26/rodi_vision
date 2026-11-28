import path from 'node:path'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  resolve: {
    // Visor 3D compartido con la web del taller y el informe (../shared/car3d.js)
    alias: { '@shared': path.resolve(import.meta.dirname, '../shared') },
    // ../shared no tiene node_modules: three se resuelve siempre desde la app
    dedupe: ['three'],
  },
  // host: true -> accesible desde el móvil en la misma Wi-Fi (npm run dev)
  server: {
    host: true,
    port: 5173,
    fs: { allow: ['..'] },
    // No recargar la página cuando Xcode o Android Studio compilan
    watch: { ignored: ['**/android/**', '**/ios/**'] },
  },
})
