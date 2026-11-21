import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { defineConfig, type Plugin } from "vitest/config";
import react from "@vitejs/plugin-react";

// Built into app/static, served by the local API (app/api/server.py) on 127.0.0.1.
// `npm run dev` proxies the API, the brand assets and the classic workbench to a running
// `python -m desktop --browser --port 5006`.
const backend = process.env.FREYJA_BACKEND ?? "http://127.0.0.1:5006";

/** sha256 of the front end's sources, so tests can tell a stale app/static from a current
 * one (tests/test_ui_bundle.py computes the same hash; line endings are normalised). */
export function sourceHash(root: string): string {
  const files: string[] = [];
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) walk(path);
      else if (!name.endsWith(".test.ts") && !name.endsWith(".test.tsx")) files.push(path);
    }
  };
  for (const part of ["src", "public"]) walk(join(root, part));
  for (const name of ["index.html", "package.json", "vite.config.ts"]) files.push(join(root, name));
  const hash = createHash("sha256");
  for (const path of files.map((p) => relative(root, p).split(sep).join("/")).sort()) {
    hash.update(path + "\0");
    hash.update(readFileSync(join(root, path), "utf8").replace(/\r\n/g, "\n") + "\0");
  }
  return hash.digest("hex");
}

function buildInfo(): Plugin {
  return {
    name: "freyja-build-info",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "build-info.json",
        source: JSON.stringify({ source_sha256: sourceHash(__dirname) }, null, 2) + "\n",
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), buildInfo()],
  base: "/",
  build: {
    outDir: "../app/static",
    emptyOutDir: true,
    assetsDir: "ui",
    sourcemap: false,
    target: "es2020",
  },
  server: {
    proxy: {
      "/api": backend,
      "/assets": backend,
      "/classic": { target: backend, ws: true },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
  },
});
