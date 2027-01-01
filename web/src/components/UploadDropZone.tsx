import type { DragEvent } from "react";
import { Button } from "./Button";
import { FormActions } from "./FormActions";
import { Icon } from "./Icon";

export interface UploadDropZoneProps {
  dragActive: boolean;
  hasListSummary: boolean;
  onDragActiveChange: (active: boolean) => void;
  onDrop: (event: DragEvent<HTMLDivElement>) => void;
  onBrowseFiles: () => void;
  onChooseFolder: () => void;
  onChooseZip: () => void;
  onChooseList: () => void;
  onRemoveList: () => void;
  /** The public demo takes one PDF: no folder, ZIP or list. */
  singlePdfOnly?: boolean;
}

export function UploadDropZone({
  dragActive,
  hasListSummary,
  onDragActiveChange,
  onDrop,
  onBrowseFiles,
  onChooseFolder,
  onChooseZip,
  onChooseList,
  onRemoveList,
  singlePdfOnly = false,
}: UploadDropZoneProps) {
  return (
    <section
      className={dragActive ? "drop-zone drop-zone-active" : "drop-zone"}
      aria-label="Drop PDFs or ZIP here"
      onDragOver={(event) => {
        event.preventDefault();
        onDragActiveChange(true);
      }}
      onDragLeave={() => onDragActiveChange(false)}
      onDrop={onDrop}
    >
      <div className="drop-zone-icon">
        <Icon name="upload_file" size="lg" />
      </div>
      <h2>{singlePdfOnly ? "Drag and drop one PDF" : "Drag and drop PDFs, a folder or one ZIP archive"}</h2>
      <p className="muted-text">
        Oversized, password-protected, scanned, and duplicate files are flagged automatically.
      </p>
      <FormActions>
        <Button type="button" variant="secondary" onClick={onBrowseFiles}>
          Browse files
        </Button>
        {singlePdfOnly ? null : (
          <>
            <Button type="button" variant="secondary" onClick={onChooseFolder}>
              Choose folder
            </Button>
            <Button type="button" variant="secondary" onClick={onChooseZip}>
              Choose ZIP
            </Button>
            <Button type="button" variant="secondary" onClick={onChooseList}>
              Choose Excel list
            </Button>
            {hasListSummary ? (
              <Button type="button" variant="link-danger" onClick={onRemoveList}>
                Remove list
              </Button>
            ) : null}
          </>
        )}
      </FormActions>
    </section>
  );
}
