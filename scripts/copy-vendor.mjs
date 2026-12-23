import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const rootDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");

const assets = [
  ["node_modules/alpinejs/dist/cdn.min.js", "src/static/vendor/js/alpine.min.js"],
  ["node_modules/gsap/dist/gsap.min.js", "src/static/vendor/js/gsap.min.js"],
  [
    "node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2",
    "src/static/vendor/fonts/inter-latin-wght-normal.woff2",
  ],
  [
    "node_modules/@fontsource-variable/inter/files/inter-latin-ext-wght-normal.woff2",
    "src/static/vendor/fonts/inter-latin-ext-wght-normal.woff2",
  ],
  [
    "node_modules/material-icons/iconfont/material-icons-round.woff2",
    "src/static/vendor/fonts/material-icons-round.woff2",
  ],
];

for (const [srcRel, destRel] of assets) {
  const src = resolve(rootDir, srcRel);
  const dest = resolve(rootDir, destRel);
  mkdirSync(dirname(dest), { recursive: true });
  copyFileSync(src, dest);
}
