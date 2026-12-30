// @ts-check
import { defineConfig } from "astro/config";

export default defineConfig({
  // "/" locally, the site's own path on GitHub Pages (.github/workflows/pages.yml).
  base: process.env.SITE_BASE ?? "/",
});
