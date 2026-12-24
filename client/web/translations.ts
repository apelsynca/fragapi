import { paraglideVitePlugin } from '@inlang/paraglide-js'

export const translations = () =>
  paraglideVitePlugin({
    project: './project.inlang',
    outdir: './src/paraglide',
    cookieName: 'PARAGLIDE_LOCALE',
    strategy: ['url', 'cookie', 'preferredLanguage', 'baseLocale'],
    urlPatterns: [
      {
        pattern: '/',
        localized: [
          ['ru', '/ru'],
          ['en', '/en'],
        ],
      },
    ],
  })
