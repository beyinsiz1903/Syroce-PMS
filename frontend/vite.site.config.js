import appConfig from './vite.config.js';

// The public marketing site: the same pages as the application build, without
// the application itself. Run through scripts/build-public-site.mjs.
export default async () => {
  const origin = process.env.VITE_PUBLIC_SITE_ORIGIN;
  if (!origin) throw new Error('VITE_PUBLIC_SITE_ORIGIN is required for the public site build.');
  const config = await appConfig();
  return {
    ...config,
    publicDir: false,
    plugins: [
      ...config.plugins.filter(plugin => plugin?.name !== 'syroce-offline-asset-manifest'),
      {
        name: 'syroce-public-site-html',
        transformIndexHtml: {
          order: 'pre',
          handler: html => html
            .replaceAll('https://pms.syroce.com', origin)
            .replace('/src/index.jsx', '/src/publicSiteEntry.jsx')
            .replace(/\s*<link rel="manifest"[^>]*>/, ''),
        },
      },
    ],
    build: { ...config.build, outDir: 'build-site', emptyOutDir: true },
  };
};
