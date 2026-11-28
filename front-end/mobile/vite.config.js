import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  // host: true -> accesible desde el móvil en la misma Wi-Fi (npm run dev)
  server: { host: true, port: 5173 },
})
