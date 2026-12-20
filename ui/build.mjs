import { build } from "esbuild";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const cssPath = resolve(here, "src", "styles.css");
const entryPath = resolve(here, "src", "main.ts");
const outHtmlPath = resolve(here, "..", "src", "chat_duel_mcp", "assets", "overview.html");

const result = await build({
  entryPoints: [entryPath],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2020"],
  write: false,
});

const jsCode = result.outputFiles[0].text.replace(/\r\n/g, "\n").replace(/<\/script>/gi, "<\\/script>");
const cssCode = readFileSync(cssPath, "utf8").replace(/\r\n/g, "\n").replace(/<\/style>/gi, "<\\/style>");

const html = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Chat Duel — Live Overview</title>
  <style>${cssCode}</style>
</head>
<body>
  <div id="root"></div>
  <script>${jsCode}</script>
</body>
</html>
`;

mkdirSync(dirname(outHtmlPath), { recursive: true });
writeFileSync(outHtmlPath, html.replace(/\r\n/g, "\n"), "utf8");
const kb = (Buffer.byteLength(html, "utf8") / 1024).toFixed(1);
console.log(`Built ${outHtmlPath} (${kb} KB)`);
