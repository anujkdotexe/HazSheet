import { formatBytes } from "./format";

/** A file from a chosen or dropped folder, with its path inside that folder ("top/sub/a.pdf"). */
export interface PickedFile {
  file: File;
  path: string;
}

export interface FolderRules {
  pdfExtensions: ReadonlyArray<string>;
  listExtensions: ReadonlyArray<string>;
  zipExtensions: ReadonlyArray<string>;
  /** Room left in the run; leave out when the server limits are not known. */
  filesLeft?: number;
  bytesLeft?: number;
  maxFiles?: number;
  maxFileBytes?: number;
  maxRunBytes?: number;
}

export interface FolderPlan {
  pdfs: PickedFile[];
  list: PickedFile | null;
  skipped: string[];
}

const EXCEL_LOCK_PREFIX = "~$";

function hasExtension(name: string, extensions: ReadonlyArray<string>): boolean {
  const lower = name.toLowerCase();
  return extensions.some((ext) => lower.endsWith(ext.toLowerCase()));
}

/** Decide what to upload from a folder: the PDFs that fit, the one Excel list, and why the rest is left out. */
export function planFolder(picked: ReadonlyArray<PickedFile>, rules: FolderRules): FolderPlan {
  const skipped: string[] = [];
  const skip = (item: PickedFile, reason: string) => skipped.push(`${item.path} (${reason})`);
  const pdfs: PickedFile[] = [];
  const lists: PickedFile[] = [];
  let filesLeft = rules.filesLeft ?? Infinity;
  let bytesLeft = rules.bytesLeft ?? Infinity;

  for (const item of [...picked].sort((a, b) => a.path.localeCompare(b.path))) {
    const { name, size } = item.file;
    if (name.startsWith(EXCEL_LOCK_PREFIX)) {
      continue; // Excel's own lock file for an open workbook
    }
    if (hasExtension(name, rules.listExtensions)) {
      lists.push(item);
    } else if (hasExtension(name, rules.zipExtensions)) {
      skip(item, "ZIP, add it with Choose ZIP");
    } else if (!hasExtension(name, rules.pdfExtensions)) {
      skip(item, "not a PDF or Excel list");
    } else if (rules.maxFileBytes !== undefined && size > rules.maxFileBytes) {
      skip(item, `larger than ${formatBytes(rules.maxFileBytes)}`);
    } else if (filesLeft < 1) {
      skip(item, `over the limit of ${rules.maxFiles} files per run`);
    } else if (size > bytesLeft) {
      skip(item, `over the limit of ${formatBytes(rules.maxRunBytes ?? 0)} per run`);
    } else {
      pdfs.push(item);
      filesLeft -= 1;
      bytesLeft -= size;
    }
  }

  if (lists.length > 1) {
    for (const item of lists) {
      skip(item, "several Excel files, none used");
    }
  }
  return { pdfs, list: lists.length === 1 ? (lists[0] ?? null) : null, skipped };
}

function readFile(entry: FileSystemFileEntry): Promise<File> {
  return new Promise((resolve, reject) => entry.file(resolve, reject));
}

/** A directory reader hands out its entries in batches and ends with an empty one. */
async function readDirectory(entry: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const reader = entry.createReader();
  const entries: FileSystemEntry[] = [];
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => reader.readEntries(resolve, reject));
    if (batch.length === 0) {
      return entries;
    }
    entries.push(...batch);
  }
}

/** Walk dropped files and folders, subfolders included. */
export async function readDroppedEntries(
  roots: ReadonlyArray<FileSystemEntry>,
): Promise<{ picked: PickedFile[]; unreadable: string[] }> {
  const picked: PickedFile[] = [];
  const unreadable: string[] = [];
  const pending = [...roots];
  while (pending.length > 0) {
    const entry = pending.pop() as FileSystemEntry;
    const path = entry.fullPath.replace(/^\//, "");
    try {
      if (entry.isDirectory) {
        pending.push(...(await readDirectory(entry as FileSystemDirectoryEntry)));
      } else {
        picked.push({ file: await readFile(entry as FileSystemFileEntry), path });
      }
    } catch {
      unreadable.push(`${path} (could not be read)`);
    }
  }
  return { picked, unreadable };
}
