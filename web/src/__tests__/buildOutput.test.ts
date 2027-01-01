import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

/**
 * Standard XML/SVG/XHTML namespace URIs and library error-doc/localhost strings
 * embedded by React 19 and React Router 8. None of these are fetched at runtime.
 */
const ALLOWED_NAMESPACE_URLS = new Set<string>([
  "http://www.w3.org/2000/svg",
  "http://www.w3.org/1999/xhtml",
  "http://www.w3.org/1998/Math/MathML",
  "http://www.w3.org/1999/xlink",
  "http://www.w3.org/XML/1998/namespace",
  "http://localhost",
  "https://react.dev/errors/",
  "https://reactrouter.com/en/main/routers/picking-a-router.",
  "https://github.com/ungap/url-search-params.",
]);

const URL_RE = /https?:\/\/[^\s"'`<>\\)]+/gi;

function walkDistFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkDistFiles(full));
    } else if (/\.(html|js|css|mjs)$/i.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

const BUILT = fs.existsSync(path.resolve(import.meta.dirname, "../../dist/index.html"));

// These read the built files, so they are reported as skipped until `npm run build` has run.
describe.skipIf(!BUILT)("web/dist external URL scan", () => {
  it("contains no external http:// or https:// URLs outside allowed XML/SVG namespace strings", () => {
    const distDir = path.resolve(import.meta.dirname, "../../dist");
    const disallowed: string[] = [];
    for (const file of walkDistFiles(distDir)) {
      const base = file.split(/[\\/]/).pop() ?? "";
      // pdfjs-dist worker and lazy PageViewer chunk contain static XFA/XMP XML namespaces and URL-parser literals, never fetched.
      if (base.startsWith("pdf.worker.min-") || base.startsWith("PageViewer-")) {
        continue;
      }
      const text = fs.readFileSync(file, "utf8");
      let m: RegExpExecArray | null;
      URL_RE.lastIndex = 0;
      while ((m = URL_RE.exec(text)) !== null) {
        const found = m[0];
        if (!ALLOWED_NAMESPACE_URLS.has(found)) {
          disallowed.push(`${path.relative(distDir, file)}: ${found}`);
        }
      }
    }
    expect(disallowed).toEqual([]);
  });
});
