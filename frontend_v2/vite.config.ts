import { defineConfig, type ProxyOptions } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { readFileSync } from 'fs'
import { resolve } from 'path'

// 从 server_port.json 自动读取后端端口和前端端口
let backendPort = 5500
let frontendPort = 5380
try {
  const portFile = resolve(__dirname, '..', 'server_port.json')
  const data = JSON.parse(readFileSync(portFile, 'utf-8'))
  if (data.port) backendPort = data.port
  if (data.frontend_port) frontendPort = data.frontend_port
  console.log(`✅ 后端端口: ${backendPort}, 前端首选端口: ${frontendPort}`)
} catch {
  console.log(`⚠️ 未找到 server_port.json，使用默认端口 (后端:${backendPort}, 前端:${frontendPort})`)
}

const backendOrigin = `http://127.0.0.1:${backendPort}`
const apiProxy: Record<string, ProxyOptions> = {
  '/api': {
    target: backendOrigin,
    changeOrigin: true,
    configure(proxy) {
      proxy.on('proxyReq', (outgoing, req) => {
        if (req.method !== 'POST' || !/^\/api\/provider-accounts\/[^/?]+\/oauth(?:\?|$)/.test(req.url ?? '')) return

        // 只转发来自本机当前监听端口的授权。Vite 自动换端口或指定 --port 时配置值可能已过时。
        const { localPort, remoteAddress } = req.socket
        const local = remoteAddress === '127.0.0.1' || remoteAddress === '::1'
        const origin = req.headers.origin
        const samePort = origin === `http://localhost:${localPort}` || origin === `http://127.0.0.1:${localPort}`
        if (local && !origin) return
        outgoing.setHeader('Origin', local && samePort ? backendOrigin : 'null')
      })
    },
    timeout: 1200000,      // 20 minutes timeout
    proxyTimeout: 1200000, // 20 minutes proxy timeout
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss(), {
    name: 'proxycanvas-preview',
    configurePreviewServer({ httpServer, config }) {
      // 启动脚本沿用 localhost，保留浏览器在该站点保存的设置。
      if (config.preview.open !== true) return
      httpServer.once('listening', () => {
        const address = httpServer.address()
        if (address && typeof address !== 'string') config.preview.open = `http://localhost:${address.port}/`
      })
    },
  }],
  server: {
    port: frontendPort,
    host: '127.0.0.1',
    proxy: apiProxy,
  },
  preview: {
    port: frontendPort,
    host: '127.0.0.1',
    proxy: apiProxy,
  }
})
