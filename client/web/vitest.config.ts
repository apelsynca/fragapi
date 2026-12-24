import { defineConfig } from 'vitest/config'
import { translations } from './translations'

export default defineConfig({
  resolve: { tsconfigPaths: true },
  plugins: [translations()],
  test: {
    environment: 'jsdom',
    // Use the browser storage supplied by jsdom, including on Node 26.
    execArgv: ['--no-experimental-webstorage'],
  },
})
