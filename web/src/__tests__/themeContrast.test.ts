import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

function parseThemeBlocks(css: string): Record<string, Record<string, string>> {
  const blocks: Record<string, Record<string, string>> = {};
  const blockRe = /:root\[data-theme="([^"]+)"\]\s*\{([^}]*)\}/g;
  let m: RegExpExecArray | null;
  while ((m = blockRe.exec(css)) !== null) {
    const theme = m[1];
    const body = m[2];
    const vars: Record<string, string> = {};
    const varRe = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
    let vm: RegExpExecArray | null;
    while ((vm = varRe.exec(body)) !== null) {
      vars[vm[1].trim()] = vm[2].trim();
    }
    blocks[theme] = vars;
  }
  return blocks;
}

function hexToRgb(hex: string): [number, number, number] {
  const raw = hex.replace("#", "").trim();
  const clean = raw.length === 3 ? [...raw].map((ch) => ch + ch).join("") : raw;
  const num = Number.parseInt(clean, 16);
  return [(num >> 16) & 255, (num >> 8) & 255, num & 255];
}

function linearChannel(c: number): number {
  const s = c / 255;
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex);
  return 0.2126 * linearChannel(r) + 0.7152 * linearChannel(g) + 0.0722 * linearChannel(b);
}

function contrastRatio(fgHex: string, bgHex: string): number {
  const l1 = luminance(fgHex);
  const l2 = luminance(bgHex);
  const bright = Math.max(l1, l2);
  const dark = Math.min(l1, l2);
  return (bright + 0.05) / (dark + 0.05);
}

describe("theme.css WCAG AA contrast and 100% text size", () => {
  const cssPath = path.resolve(import.meta.dirname, "../styles/theme.css");
  const css = fs.readFileSync(cssPath, "utf8");
  const themes = parseThemeBlocks(css);

  it("defines light, dark, and high-contrast themes without 125/150 text size rules", () => {
    expect(Object.keys(themes).sort()).toEqual(["dark", "high-contrast", "light"]);
    expect(css).not.toContain('data-text-size="125"');
    expect(css).not.toContain('data-text-size="150"');
    expect(css).not.toContain("data-text-size");
  });

  const textPairs: ReadonlyArray<[string, string, number]> = [
    ["--text-primary", "--bg-page", 4.5],
    ["--text-primary", "--bg-surface", 4.5],
    ["--text-primary", "--bg-surface-low", 4.5],
    ["--text-primary", "--bg-surface-muted", 4.5],
    ["--text-muted", "--bg-page", 4.5],
    ["--text-muted", "--bg-surface", 4.5],
    ["--accent-primary", "--bg-page", 4.5],
    ["--accent-primary", "--bg-surface", 4.5],
    ["--accent-on-primary", "--accent-primary", 4.5],
    ["--accent-on-primary", "--accent-primary-hover", 4.5],
    ["--on-secondary-container", "--secondary-container", 4.5],
    ["--status-ready-text", "--status-ready-bg", 4.5],
    ["--status-review-text", "--status-review-bg", 4.5],
    ["--status-non-sds-text", "--status-non-sds-bg", 4.5],
    ["--status-failed-text", "--status-failed-bg", 4.5],
    ["--status-unknown-text", "--status-unknown-bg", 4.5],
    ["--danger-on", "--danger-bg", 4.5],
    ["--quote-text", "--quote-bg", 4.5],
    ["--focus-ring", "--bg-page", 3.0],
    ["--focus-ring", "--bg-surface", 3.0],
    ["--border-subtle", "--bg-surface", 3.0],
    ["--input-border", "--bg-surface", 3.0],
  ];

  it("defines a visible :focus-visible style using --focus-ring and never removes focus outline", () => {
    expect(css).toMatch(/:focus-visible\s*\{[^}]*var\(--focus-ring\)/);
    expect(css).not.toMatch(/outline\s*:\s*(none|0)\b/i);
    expect(css).toMatch(/h1\[tabindex="-1"\]:focus\s*\{[^}]*outline-color:\s*transparent/);
  });

  it("references only existing local woff2 font files in web/public/fonts", () => {
    const fontsDir = path.resolve(import.meta.dirname, "../../public/fonts");
    const fontUrlRe = /url\("\/fonts\/([^"]+)"\)/g;
    const referenced: string[] = [];
    let m: RegExpExecArray | null;
    while ((m = fontUrlRe.exec(css)) !== null) {
      referenced.push(m[1]);
    }
    expect(referenced.length).toBe(11);
    for (const fileName of referenced) {
      const fullPath = path.join(fontsDir, fileName);
      expect(fs.existsSync(fullPath), `Missing font file ${fileName}`).toBe(true);
      const header = fs.readFileSync(fullPath, "utf8").slice(0, 4);
      expect(header).toBe("wOF2");
    }
    expect(fs.existsSync(path.join(fontsDir, "NOTICE.txt"))).toBe(true);
    expect(fs.existsSync(path.join(fontsDir, "OFL-Red-Hat-Display.txt"))).toBe(true);
    expect(fs.existsSync(path.join(fontsDir, "OFL-Commissioner.txt"))).toBe(true);
    expect(fs.existsSync(path.join(fontsDir, "OFL-Spline-Sans-Mono.txt"))).toBe(true);
    expect(fs.existsSync(path.join(fontsDir, "OFL-Plus-Jakarta-Sans.txt"))).toBe(true);
    expect(fs.existsSync(path.join(fontsDir, "OFL-Instrument-Sans.txt"))).toBe(true);
  });

  for (const themeName of ["light", "dark", "high-contrast"]) {
    it(`meets WCAG AA contrast for every pair in ${themeName} theme`, () => {
      const vars = themes[themeName];
      expect(vars).toBeDefined();
      for (const [fgVar, bgVar, minRatio] of textPairs) {
        const ratio = contrastRatio(vars[fgVar], vars[bgVar]);
        expect(ratio, `${themeName}: ${fgVar} (${vars[fgVar]}) on ${bgVar} (${vars[bgVar]}) = ${ratio.toFixed(2)}`).toBeGreaterThanOrEqual(minRatio);
      }
    });
  }
});

describe("CSS class coverage in theme.css", () => {
  it("defines a CSS rule in theme.css for every static className used in pages and components", () => {
    const themeCss = fs.readFileSync(path.resolve(import.meta.dirname, "../styles/theme.css"), "utf8");
    const definedClasses = new Set(
      Array.from(themeCss.matchAll(/\.([A-Za-z_][A-Za-z0-9_-]*)/g), (m) => m[1]),
    );
    const dirs = [
      path.resolve(import.meta.dirname, "../pages"),
      path.resolve(import.meta.dirname, "../components"),
    ];
    const missing: string[] = [];
    for (const dir of dirs) {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (!entry.name.endsWith(".tsx")) {
          continue;
        }
        const src = fs.readFileSync(path.join(dir, entry.name), "utf8");
        for (const m of src.matchAll(/className="([^"]+)"/g)) {
          for (const cls of m[1].split(/\s+/).filter(Boolean)) {
            if (!definedClasses.has(cls)) {
              missing.push(`${entry.name}: .${cls}`);
            }
          }
        }
      }
    }
    expect(missing).toEqual([]);
  });
});
