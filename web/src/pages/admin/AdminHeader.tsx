import type { ReactNode, RefObject } from "react";
import { useLocation } from "react-router";
import { FormActions } from "../../components/FormActions";
import { LinkButton } from "../../components/LinkButton";
import { PageHeader } from "../../components/PageHeader";

export interface AdminPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

const SECTIONS = [
  { to: "/admin", label: "Overview" },
  { to: "/admin/users", label: "Users" },
  { to: "/admin/activity", label: "Activity log" },
  { to: "/admin/lessons", label: "Lessons" },
];

/** Page title with the admin sections beside it. */
export function AdminHeader({ headingRef, title, children }: AdminPageProps & { title: string; children?: ReactNode }) {
  const { pathname } = useLocation();
  return (
    <PageHeader>
      <h1 ref={headingRef} tabIndex={-1} className="page-title">
        {title}
      </h1>
      <FormActions>
        {children}
        <span className="segmented">
          {SECTIONS.map((section) => (
            <LinkButton key={section.to} to={section.to} aria-current={pathname === section.to ? "page" : undefined}>
              {section.label}
            </LinkButton>
          ))}
        </span>
      </FormActions>
    </PageHeader>
  );
}
