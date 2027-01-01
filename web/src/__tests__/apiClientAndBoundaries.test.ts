import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClientError, apiClient, setUnauthorizedHandler } from "../api/client";
import { formatBytes, formatLocalDate, formatMoney, formatRunLabel, formatUsd } from "../utils/format";

function collectProductionSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "mocks" || entry.name === "__tests__" || entry.name === "dev") {
        continue;
      }
      out.push(...collectProductionSourceFiles(full));
    } else if (/\.(ts|tsx|css)$/.test(entry.name) && !/\.test\.(ts|tsx)$/.test(entry.name) && entry.name !== "testSetup.ts") {
      out.push(full);
    }
  }
  return out;
}

describe("apiClient behaviour", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    setUnauthorizedHandler(null);
  });

  it("sends credentials=include, normalizes errors, invokes 401 handler once, and never retries", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "Not authenticated" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const on401 = vi.fn();
    setUnauthorizedHandler(on401);

    let caught: unknown;
    try {
      await apiClient.getMeta();
    } catch (err) {
      caught = err;
    }

    expect(caught).toBeInstanceOf(ApiClientError);
    expect((caught as ApiClientError).status).toBe(401);
    expect((caught as ApiClientError).message).toBe("Not authenticated");
    expect(on401).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ credentials: "include" });
  });

  it("shares error and 401 handling for blob requests", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "Blob auth expired" }), {
        status: 401,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const on401 = vi.fn();
    setUnauthorizedHandler(on401);

    await expect(apiClient.exportRun("run-1", { mode: "ready_only", format: "xlsx" })).rejects.toThrow(
      "Blob auth expired",
    );
    expect(on401).toHaveBeenCalledTimes(1);
  });
});

describe("shared formatters", () => {
  it("formats bytes, money, usd, local dates, and run labels consistently", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2.0 KB");
    expect(formatBytes(2 * 1024 * 1024)).toBe("2.0 MB");
    expect(formatMoney(1.23456, "$")).toBe("$1.2346");
    expect(formatMoney("unknown", "$")).toBe("unknown");
    expect(formatMoney(null, "$")).toBe("unknown");
    expect(formatUsd(1.5)).toBe("$1.50");
    expect(formatUsd("unknown")).toBe("unknown");
    expect(formatLocalDate(null)).toBe("—");
    expect(formatRunLabel("run_1", "not-a-date")).toBe("run_1");
  });
});

describe("production source boundaries", () => {
  const srcRoot = path.resolve(import.meta.dirname, "..");
  const prodFiles = collectProductionSourceFiles(srcRoot);

  it("never imports from mocks in production source files", () => {
    for (const file of prodFiles) {
      const text = fs.readFileSync(file, "utf8");
      expect(text, `Mock import found in ${file}`).not.toMatch(/from\s+["'][^"']*mocks[^"']*["']/);
    }
  });

  it("does not hardcode backend field keys or status/lifecycle names in production source files", () => {
    const forbiddenLiterals = [
      "Needs Review",
      "Not an SDS",
      "Not reviewed",
      "Left unresolved",
      "Sent back",
      "jurisdiction_source",
      "revision_date_kind",
      "sds_identifiers",
      "has_exposure_scenario",
      "format_type",
      "sections_found",
      "boundary_verdict",
    ];
    for (const file of prodFiles) {
      const text = fs.readFileSync(file, "utf8");
      for (const lit of forbiddenLiterals) {
        expect(text, `Forbidden backend literal ${lit} found in ${file}`).not.toContain(lit);
      }
    }
  });
});
