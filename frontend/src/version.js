// Written by vite.config.js at build time. SITE_BUILD changes with every build, so an open
// page can tell that the server now has a newer bundle (components/UpdateBanner.jsx).
/* global __SITE_VERSION__, __SITE_BUILD__ */
export const SITE_VERSION = typeof __SITE_VERSION__ === 'string' ? __SITE_VERSION__ : 'dev'
export const SITE_BUILD = typeof __SITE_BUILD__ === 'string' ? __SITE_BUILD__ : 'dev'
