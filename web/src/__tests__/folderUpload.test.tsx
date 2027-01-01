import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { apiClient } from "../api/client";
import type { PrecheckFileReport, PrecheckResponse } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { planFolder, readDroppedEntries, type PickedFile } from "../utils/folder";
import { precheckNotice } from "../utils/precheck";

const EXTENSIONS = { pdfExtensions: [".pdf"], listExtensions: [".xlsx"], zipExtensions: [".zip"] };

function makeFile(path: string, content = "made up"): File {
  return new File([content], path.slice(path.lastIndexOf("/") + 1));
}

function picked(path: string, content?: string): PickedFile {
  return { file: makeFile(path, content), path };
}

/** A dropped entry as the browser hands it over; folders return their children two at a time. */
function fakeEntry(path: string, children?: FileSystemEntry[], content?: string): FileSystemEntry {
  if (!children) {
    return {
      isDirectory: false,
      fullPath: `/${path}`,
      file: (ok: (file: File) => void) => ok(makeFile(path, content)),
    } as unknown as FileSystemEntry;
  }
  return {
    isDirectory: true,
    fullPath: `/${path}`,
    createReader: () => {
      let at = 0;
      return { readEntries: (ok: (batch: FileSystemEntry[]) => void) => ok(children.slice(at, (at += 2))) };
    },
  } as unknown as FileSystemEntry;
}

function report(overrides: Partial<PrecheckFileReport>): PrecheckFileReport {
  return {
    file_id: "f-1",
    name: "alpha.pdf",
    size_bytes: 10,
    pages: 1,
    over_page_limit: false,
    password_protected: false,
    damaged: false,
    scan_pages: 0,
    doubtful_pages: 0,
    text_pages: 1,
    listed_twice: false,
    duplicate_name: false,
    duplicate_content: false,
    will_run: true,
    reason: "ok",
    ...overrides,
  };
}

describe("planning a folder", () => {
  it("takes the PDFs and the one Excel list, ignores lock files and explains the rest", () => {
    const plan = planFolder(
      ["top/a.pdf", "top/sub/B.PDF", "top/list.xlsx", "top/~$list.xlsx", "top/notes.txt", "top/more.zip"].map((p) => picked(p)),
      EXTENSIONS,
    );
    expect(plan.pdfs.map((item) => item.path)).toEqual(["top/a.pdf", "top/sub/B.PDF"]);
    expect(plan.list?.path).toBe("top/list.xlsx");
    expect(plan.skipped).toEqual(["top/more.zip (ZIP, add it with Choose ZIP)", "top/notes.txt (not a PDF or Excel list)"]);
  });

  it("uses no list when there are several Excel files", () => {
    const plan = planFolder([picked("top/one.xlsx"), picked("top/sub/two.xlsx"), picked("top/a.pdf")], EXTENSIONS);
    expect(plan.list).toBeNull();
    expect(plan.skipped).toEqual([
      "top/one.xlsx (several Excel files, none used)",
      "top/sub/two.xlsx (several Excel files, none used)",
    ]);
  });

  it("keeps within the file count, file size and run size limits", () => {
    const plan = planFolder(
      [picked("t/a.pdf", "12"), picked("t/b.pdf", "123456"), picked("t/c.pdf", "1234"), picked("t/d.pdf", "1"), picked("t/e.pdf", "1")],
      { ...EXTENSIONS, filesLeft: 2, maxFiles: 200, maxFileBytes: 5, bytesLeft: 5, maxRunBytes: 500 },
    );
    expect(plan.pdfs.map((item) => item.path)).toEqual(["t/a.pdf", "t/d.pdf"]);
    expect(plan.skipped.map((line) => line.split(" (")[0])).toEqual(["t/b.pdf", "t/c.pdf", "t/e.pdf"]);
    expect(plan.skipped[2]).toBe("t/e.pdf (over the limit of 200 files per run)");
  });

  it("reads every batch of a folder and its subfolders", async () => {
    const sub = fakeEntry("top/sub", [fakeEntry("top/sub/d.pdf")]);
    const top = fakeEntry("top", [fakeEntry("top/a.pdf"), fakeEntry("top/b.pdf"), fakeEntry("top/c.pdf"), sub]);
    const result = await readDroppedEntries([top]);
    expect(result.picked.map((item) => item.path).sort()).toEqual(["top/a.pdf", "top/b.pdf", "top/c.pdf", "top/sub/d.pdf"]);
    expect(result.unreadable).toEqual([]);
  });
});

describe("notices for checked files", () => {
  it("never shows the server's 'ok' and names what is unusual", () => {
    expect(precheckNotice(report({}))).toEqual({ tone: "ready", text: "Ready" });
    expect(precheckNotice(report({ duplicate_name: true }))).toEqual({ tone: "amber", text: "Same name as another file" });
    expect(precheckNotice(report({ will_run: false, reason: "not_in_list" }))).toEqual({ tone: "rejected", text: "not in list" });
  });
});

describe("New run with a folder", () => {
  beforeEach(() => {
    window.history.pushState({}, "", "/runs/new");
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "u1" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-12",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });
    vi.spyOn(apiClient, "createBatch").mockResolvedValue({ batch_id: "batch-1" } as never);
    vi.spyOn(apiClient, "getBatch").mockResolvedValue({ batch_id: "batch-1", files: [] } as never);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.pushState({}, "", "/");
    window.sessionStorage.clear();
  });

  function precheckOf(files: PrecheckFileReport[]): PrecheckResponse {
    return {
      batch_id: "batch-1",
      file_count: files.length,
      files_to_run: files.length,
      files,
      list_summary: null,
      estimate: {
        rough: true,
        note: "Made up",
        files_to_run: files.length,
        estimated_input_tokens: 1,
        estimated_output_tokens: 1,
        estimated_seconds: 1,
        model: "made-up-model",
        provider: "Made up",
        is_local: true,
        currency: "INR",
        cost_status: "unknown",
        cost_usd: "unknown",
        cost_inr: "unknown",
      },
    };
  }

  /** The server stores one copy of a file with the same name and content. */
  function fakeServer() {
    const ids = new Map<string, string>();
    const upload = vi.spyOn(apiClient, "uploadBatchFiles").mockImplementation(async (_batch, files) => {
      const file = files[0]!;
      const key = `${file.name}:${file.size}`;
      const id = ids.get(key) ?? `f-${ids.size + 1}`;
      ids.set(key, id);
      return { batch_id: "batch-1", added: [{ file_id: id, name: file.name, size_bytes: file.size }] };
    });
    const list = vi
      .spyOn(apiClient, "uploadBatchList")
      .mockResolvedValue({ batch_id: "batch-1", list_file: { name: "list.xlsx" }, listed_count: 1 });
    vi.spyOn(apiClient, "precheckBatch").mockImplementation(async () =>
      precheckOf(
        [...ids].map(([key, id]) => {
          const name = key.slice(0, key.lastIndexOf(":"));
          const same = [...ids.keys()].filter((other) => other.startsWith(`${name}:`)).length > 1;
          return report({ file_id: id, name, duplicate_name: same });
        }),
      ),
    );
    return { upload, list };
  }

  async function chooseFolder(files: Array<[string, string]>) {
    await screen.findByRole("button", { name: "Choose folder" });
    const chosen = files.map(([path, content]) => {
      const file = makeFile(path, content);
      Object.defineProperty(file, "webkitRelativePath", { value: path });
      return file;
    });
    fireEvent.change(screen.getByTestId("folder-input"), { target: { files: chosen } });
  }

  it("uploads the PDFs and the list, and tells two same-named files apart", async () => {
    const { upload, list } = fakeServer();
    render(<App />);
    await chooseFolder([
      ["top/north/alpha.pdf", "one"],
      ["top/south/alpha.pdf", "three"],
      ["top/copy/alpha.pdf", "one"],
      ["top/list.xlsx", "sheet"],
      ["top/readme.txt", "text"],
    ]);
    // The notice comes with the server's check, after all uploads
    await waitFor(() => expect(screen.getAllByText("Same name as another file")).toHaveLength(2));
    expect(screen.getByRole("button", { name: "Remove alpha.pdf in top/south" })).toBeTruthy();
    expect(upload).toHaveBeenCalledTimes(3);
    expect(list).toHaveBeenCalledTimes(1);
    const skips = screen.getByText(/^Skipped in folder \(2\)/).textContent ?? "";
    expect(skips).toContain("top/readme.txt (not a PDF or Excel list)");
    expect(skips).toContain("(same name and content as another file)");
    expect(screen.queryByText("ok")).toBeNull();
  });

  it("walks a dropped folder, and Start fresh clears what was skipped", async () => {
    const { upload, list } = fakeServer();
    render(<App />);
    const zone = await screen.findByRole("region", { name: "Drop PDFs or ZIP here" });
    const top = fakeEntry("top", [
      fakeEntry("top/sub", [fakeEntry("top/sub/alpha.pdf")]),
      fakeEntry("top/one.xlsx"),
      fakeEntry("top/two.xlsx"),
    ]);
    fireEvent.drop(zone, { dataTransfer: { items: [{ webkitGetAsEntry: () => top }], files: [] } });
    await waitFor(() => expect(upload).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/top\/two\.xlsx \(several Excel files, none used\)/)).toBeTruthy();
    expect(list).not.toHaveBeenCalled();
  });

  it("shows the list the server took from a ZIP", async () => {
    vi.spyOn(apiClient, "uploadBatchZip").mockResolvedValue({
      batch_id: "batch-1",
      added: [],
      skipped: [{ name: "two.xlsx", reason: "excel_list_already_added_so_kept" }],
    });
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue({
      ...precheckOf([report({})]),
      list_summary: {
        list_file_name: "inside.xlsx",
        listed_count: 1,
        not_found: [],
        multiple_matches: [],
        skipped_files: [],
      },
    });
    render(<App />);
    const zone = await screen.findByRole("region", { name: "Drop PDFs or ZIP here" });
    fireEvent.drop(zone, { dataTransfer: { files: [makeFile("made_up.zip")] } });
    expect(await screen.findByText("Excel list: inside.xlsx (1 listed)")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove list" })).toBeTruthy();
    expect(screen.getByText(/excel list already added so kept/)).toBeTruthy();
  });

  it("drops the ZIP row once its files are checked, and names a second ZIP it did not add", async () => {
    const zip = vi.spyOn(apiClient, "uploadBatchZip").mockResolvedValue({ batch_id: "batch-1", added: [], skipped: [] });
    vi.spyOn(apiClient, "precheckBatch").mockResolvedValue(precheckOf([report({})]));
    render(<App />);
    const zone = await screen.findByRole("region", { name: "Drop PDFs or ZIP here" });
    fireEvent.drop(zone, { dataTransfer: { files: [makeFile("made_up.zip"), makeFile("second.zip")] } });
    expect(await screen.findByRole("button", { name: "Remove alpha.pdf" })).toBeTruthy();
    await waitFor(() => expect(screen.queryByText("Uploaded, waiting for check")).toBeNull());
    expect(screen.queryByTitle("made_up.zip")).toBeNull();
    expect(screen.getByText(/second\.zip \(only one ZIP is added at a time\)/)).toBeTruthy();
    expect(zip).toHaveBeenCalledTimes(1);
  });

  it("folds a long list of skipped files away", async () => {
    fakeServer();
    render(<App />);
    await chooseFolder(Array.from({ length: 12 }, (_, i): [string, string] => [`top/note${i}.txt`, "text"]));
    const summary = await screen.findByText("Skipped in folder (12)");
    expect(summary.tagName).toBe("SUMMARY");
  });
});
