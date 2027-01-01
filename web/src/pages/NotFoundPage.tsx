import type { RefObject } from "react";
import { Card } from "../components/Card";
import { FormActions } from "../components/FormActions";
import { LinkButton } from "../components/LinkButton";

interface NotFoundPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

export function NotFoundPage({ headingRef }: NotFoundPageProps) {
  return (
    <Card className="notfound-card" aria-labelledby="not-found-heading">
      <h1 id="not-found-heading" ref={headingRef} tabIndex={-1}>
        Page not found
      </h1>
      <p>The page you requested does not exist.</p>
      <FormActions>
        <LinkButton to="/">Home</LinkButton>
        <LinkButton to="/runs/new" variant="primary">
          Go to New run
        </LinkButton>
      </FormActions>
    </Card>
  );
}
