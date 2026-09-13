/**
 * The extension ships as a single file.
 *
 * A .vsix with a node_modules tree would carry @ember-ai/core's whole
 * dependency graph and every transitive file; bundling keeps the install small
 * and makes "which version of core is in there" a question with one answer.
 *
 * `vscode` stays external — it isn't a package, it's an API the host injects.
 */

import { build } from "esbuild";

await build({
  entryPoints: ["src/extension.ts"],
  bundle: true,
  outfile: "dist/extension.js",
  platform: "node",
  target: "node20",
  format: "cjs",
  external: ["vscode"],
  sourcemap: true,
  minify: process.argv.includes("--minify"),
  logLevel: "info",
});
