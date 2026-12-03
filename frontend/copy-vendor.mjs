// Копирует сторонние JS-файлы из node_modules в static/dist (без CDN).
import { copyFileSync, mkdirSync } from "node:fs";

mkdirSync("static/dist", { recursive: true });
copyFileSync("node_modules/htmx.org/dist/htmx.min.js", "static/dist/htmx.min.js");
console.log("htmx скопирован в static/dist/htmx.min.js");
