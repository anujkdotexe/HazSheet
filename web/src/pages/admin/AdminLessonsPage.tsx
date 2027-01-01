import { useState } from "react";
import { ApiClientError, adminApi } from "../../api/client";
import type { Lesson } from "../../api/types";
import { Button } from "../../components/Button";
import { Dialog } from "../../components/Dialog";
import { FormActions } from "../../components/FormActions";
import { Table } from "../../components/Table";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

const STATUS_WORDS: Record<Lesson["status"], string> = {
  proposed: "Waiting for approval",
  active: "In use",
  disabled: "Turned off",
};

type Pending = { kind: "approve" | "disable"; lesson: Lesson };

/** Lessons learnt from reviewed records. None is used until an Admin approves it. */
export function AdminLessonsPage({ headingRef }: AdminPageProps) {
  const { data, error, reload } = useLoad("lessons", adminApi.listLessons);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  function open(next: Pending) {
    setActionError(null);
    setPending(next);
  }

  async function confirm() {
    if (!pending) return;
    setBusy(true);
    setActionError(null);
    try {
      if (pending.kind === "approve") await adminApi.approveLesson(pending.lesson.id, pending.lesson.version);
      else await adminApi.disableLesson(pending.lesson.id);
      setPending(null);
      reload();
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "The change was not saved.");
    } finally {
      setBusy(false);
    }
  }

  // Lessons waiting for a decision come first.
  const rows = [...(data?.lessons ?? [])].sort(
    (a, b) => Number(b.status === "proposed") - Number(a.status === "proposed") || a.id.localeCompare(b.id) || b.version - a.version,
  );

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title="Lessons" />
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <Table
          caption="Lessons"
          captionHidden
          columns={[
            { key: "lesson", header: "Lesson", render: (l) => `${l.id} version ${l.version}` },
            {
              key: "when",
              header: "Applies to",
              render: (l) => [l.field_label, l.situation.language, l.scope].filter(Boolean).join(", "),
            },
            { key: "what", header: "What to do", render: (l) => l.what_to_do },
            { key: "example", header: "Example", render: (l) => l.example },
            { key: "status", header: "Status", render: (l) => STATUS_WORDS[l.status] },
            {
              key: "actions",
              header: "Actions",
              render: (l) => (
                <FormActions>
                  {l.status === "proposed" ? (
                    <Button type="button" variant="link" onClick={() => open({ kind: "approve", lesson: l })}>
                      Approve
                    </Button>
                  ) : null}
                  {l.status !== "disabled" ? (
                    <Button type="button" variant="link" onClick={() => open({ kind: "disable", lesson: l })}>
                      Turn off
                    </Button>
                  ) : null}
                </FormActions>
              ),
            },
          ]}
          rows={rows}
          getRowKey={(l) => `${l.id}:${l.version}`}
          emptyTitle="No lessons"
          emptyNextStep="A lesson can be proposed from a reviewed record."
        />
      )}
      {pending ? (
        <Dialog
          open
          title={pending.kind === "approve" ? `Approve ${pending.lesson.id}?` : `Turn off ${pending.lesson.id}?`}
          confirmLabel={pending.kind === "approve" ? "Approve" : "Turn off"}
          busy={busy}
          onConfirm={() => void confirm()}
          onClose={() => setPending(null)}
        >
          <p>{pending.lesson.what_to_do}</p>
          <p className="muted-note">
            {pending.kind === "approve"
              ? "New runs will use this version. An earlier version of this lesson stops being used."
              : "Every version of this lesson stops being used."}
          </p>
          {actionError ? (
            <p className="form-error" role="alert">
              {actionError}
            </p>
          ) : null}
        </Dialog>
      ) : null}
    </div>
  );
}
