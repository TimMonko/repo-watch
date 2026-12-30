/** A path inside the site, under its base path. */
export function href(path = ""): string {
  return import.meta.env.BASE_URL.replace(/\/?$/, "/") + path;
}
