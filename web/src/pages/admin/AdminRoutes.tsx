import type { RefObject } from "react";
import { Route, Routes } from "react-router";
import { useAppSession } from "../../state/useAppSession";
import { NotFoundPage } from "../NotFoundPage";
import { AdminActivityPage } from "./AdminActivityPage";
import { AdminLessonsPage } from "./AdminLessonsPage";
import { AdminOverviewPage } from "./AdminOverviewPage";
import { AdminRecordPage } from "./AdminRecordPage";
import { AdminRunPage, AdminUserRunsPage } from "./AdminFilesPages";
import { AdminUsersPage } from "./AdminUsersPage";

/** Admin screens. Hiding them is a convenience; the server checks the role on every request. */
export function AdminRoutes({ headingRef }: { headingRef: RefObject<HTMLHeadingElement | null> }) {
  const { session } = useAppSession();
  if (session?.role !== "admin") {
    return <NotFoundPage headingRef={headingRef} />;
  }
  return (
    <Routes>
      <Route index element={<AdminOverviewPage headingRef={headingRef} />} />
      <Route path="users" element={<AdminUsersPage headingRef={headingRef} />} />
      <Route path="activity" element={<AdminActivityPage headingRef={headingRef} />} />
      <Route path="lessons" element={<AdminLessonsPage headingRef={headingRef} />} />
      <Route path="users/:userId" element={<AdminUserRunsPage headingRef={headingRef} />} />
      <Route path="users/:userId/runs/:runId" element={<AdminRunPage headingRef={headingRef} />} />
      <Route path="users/:userId/records/:recordId" element={<AdminRecordPage headingRef={headingRef} />} />
      <Route path="*" element={<NotFoundPage headingRef={headingRef} />} />
    </Routes>
  );
}
