import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  outputDir: './output/e2e',
  workers: 1, // One active court per server.
  webServer: {
    command: 'cd .. && PYTHONPATH=. python3 web/e2e/server.py',
    wait: { stderr: /Uvicorn running on (?<game_url>http:\/\/127\.0\.0\.1:\d+)/ },
    gracefulShutdown: { signal: 'SIGINT', timeout: 0 },
  },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1211, height: 908 } } },
    { name: 'wide', use: { viewport: { width: 1440, height: 900 } } },
  ],
  use: { screenshot: 'only-on-failure' },
});
