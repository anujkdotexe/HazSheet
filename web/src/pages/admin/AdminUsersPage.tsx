import { useState } from "react";
import { Link } from "react-router";
import { ApiClientError, adminApi } from "../../api/client";
import type { AdminUser, UserRole } from "../../api/types";
import { Button } from "../../components/Button";
import { Dialog } from "../../components/Dialog";
import { FormActions } from "../../components/FormActions";
import { FormField } from "../../components/FormField";
import { Table } from "../../components/Table";
import { useAppSession } from "../../state/useAppSession";
import { formatLocalDate, formatMoney } from "../../utils/format";
import { AdminHeader, type AdminPageProps } from "./AdminHeader";
import { LoadGate } from "./LoadGate";
import { useLoad } from "./useLoad";

type Pending = { kind: "add" } | { kind: "status" | "role" | "password"; user: AdminUser };

const ROLE_OPTIONS = [
  { value: "user", label: "User" },
  { value: "admin", label: "Admin" },
];

const roleLabel = (role: UserRole) => (role === "admin" ? "Admin" : "User");

function dialogTitle(pending: Pending): string {
  if (pending.kind === "add") return "Add user";
  const name = pending.user.user_id;
  if (pending.kind === "password") return `Reset password for ${name}`;
  if (pending.kind === "role") return `Make ${name} ${pending.user.role === "admin" ? "a User" : "an Admin"}?`;
  return `${pending.user.active ? "Disable" : "Enable"} ${name}?`;
}

function dialogNote(pending: Pending): string {
  if (pending.kind === "add") return "Give the user this password yourself. It is not shown again.";
  if (pending.kind === "password") return "Their open sessions end. Give them the new password yourself.";
  if (pending.kind === "role") {
    return pending.user.role === "admin"
      ? "They can no longer open the Admin screens."
      : "They can manage users and read every user's files.";
  }
  return pending.user.active
    ? "They are signed out, cannot sign in, and their running run stops. Nothing of theirs is deleted."
    : "They can sign in again.";
}

export function AdminUsersPage({ headingRef }: AdminPageProps) {
  const { session } = useAppSession();
  const { data, error, reload } = useLoad("users", adminApi.listUsers);
  const [pending, setPending] = useState<Pending | null>(null);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<UserRole>("user");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  function open(next: Pending) {
    setName("");
    setPassword("");
    setRole("user");
    setActionError(null);
    setPending(next);
  }

  async function send(action: Pending) {
    if (action.kind === "add") return adminApi.addUser({ user_id: name.trim(), password, role });
    const id = action.user.user_id;
    if (action.kind === "password") return adminApi.resetPassword(id, password);
    if (action.kind === "role") return adminApi.setRole(id, action.user.role === "admin" ? "user" : "admin");
    return adminApi.setActive(id, !action.user.active);
  }

  async function confirm() {
    if (!pending) return;
    setBusy(true);
    setActionError(null);
    try {
      await send(pending);
      setPending(null);
      if (pending.kind === "role" && pending.user.user_id === session?.user_id) {
        window.location.assign("/"); // your own role changed: load the app again
        return;
      }
      reload();
    } catch (err: unknown) {
      setActionError(err instanceof ApiClientError ? err.message : "The change was not saved.");
    } finally {
      setBusy(false);
    }
  }

  const needsPassword = pending?.kind === "add" || pending?.kind === "password";
  const activeAdmins = data?.users.filter((u) => u.role === "admin" && u.active).length ?? 0;
  // The server refuses to disable or demote the only active Admin, so neither is offered.
  const isOnlyAdmin = (u: AdminUser) => u.role === "admin" && u.active && activeAdmins === 1;

  return (
    <div className="upload-stack">
      <AdminHeader headingRef={headingRef} title="Users">
        <Button type="button" variant="primary" onClick={() => open({ kind: "add" })}>
          Add user
        </Button>
      </AdminHeader>
      {!data ? (
        <LoadGate error={error} />
      ) : (
        <>
          <Table
            caption="Users"
            captionHidden
            columns={[
              {
                key: "name",
                header: "Name",
                render: (u) => <Link to={`/admin/users/${encodeURIComponent(u.user_id)}`}>{u.user_id}</Link>,
              },
              { key: "role", header: "Role", render: (u) => roleLabel(u.role) },
              { key: "status", header: "Status", render: (u) => (u.active ? "Active" : "Disabled") },
              { key: "signin", header: "Last sign in", render: (u) => formatLocalDate(u.last_signin_at) },
              { key: "files", header: "Files this month", render: (u) => u.files_month },
              {
                key: "spend",
                header: "Spend this month",
                render: (u) =>
                  `${formatMoney(u.spend_month_usd, "$")}${u.spend_has_unknown ? " plus unknown" : ""}`,
              },
              {
                key: "actions",
                header: "Actions",
                render: (u) => (
                  <FormActions>
                    {isOnlyAdmin(u) ? null : (
                      <>
                        <Button type="button" variant="link" onClick={() => open({ kind: "role", user: u })}>
                          {u.role === "admin" ? "Make User" : "Make Admin"}
                        </Button>
                        <Button type="button" variant="link" onClick={() => open({ kind: "status", user: u })}>
                          {u.active ? "Disable" : "Enable"}
                        </Button>
                      </>
                    )}
                    <Button type="button" variant="link" onClick={() => open({ kind: "password", user: u })}>
                      Reset password
                    </Button>
                  </FormActions>
                ),
              },
            ]}
            rows={data.users}
            getRowKey={(u) => u.user_id}
          />
          <p className="muted-note">
            Select a name to read that user's files. Files and spend count runs started this month that are still saved.
          </p>
        </>
      )}
      {pending ? (
        <Dialog
          open
          title={dialogTitle(pending)}
          confirmLabel={pending.kind === "add" ? "Add user" : "Confirm"}
          busy={busy}
          confirmDisabled={(needsPassword && !password) || (pending.kind === "add" && !name.trim())}
          onConfirm={() => void confirm()}
          onClose={() => setPending(null)}
        >
          <p>{dialogNote(pending)}</p>
          {pending.kind === "add" ? (
            <FormField id="new-user-name" label="User name" value={name} onChange={setName} autoComplete="off" />
          ) : null}
          {needsPassword ? (
            <FormField
              id="new-user-password"
              label="Password"
              type="password"
              value={password}
              onChange={setPassword}
              autoComplete="new-password"
            />
          ) : null}
          {pending.kind === "add" ? (
            <FormField
              id="new-user-role"
              label="Role"
              as="select"
              value={role}
              onChange={(next) => setRole(next as UserRole)}
              options={ROLE_OPTIONS}
            />
          ) : null}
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
