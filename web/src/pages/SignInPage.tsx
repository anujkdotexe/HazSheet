import { useState, type FormEvent, type RefObject } from "react";
import { ApiClientError } from "../api/client";
import { Button } from "../components/Button";
import { FormField } from "../components/FormField";
import { Icon } from "../components/Icon";
import { useAppSession } from "../state/useAppSession";
import { ADMIN_VIEW_NOTICE } from "../utils/notices";

interface SignInPageProps {
  headingRef: RefObject<HTMLHeadingElement | null>;
}

export function SignInPage({ headingRef }: SignInPageProps) {
  const { signIn, sessionNotice } = useAppSession();
  const [userName, setUserName] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!password) {
      setErrorText("Enter your password to sign in.");
      return;
    }
    setSubmitting(true);
    setErrorText(null);
    try {
      await signIn(password, userName.trim() || undefined);
    } catch (err: unknown) {
      if (err instanceof ApiClientError) {
        setErrorText(err.message);
      } else {
        setErrorText("Sign in failed. Try again.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section className="signin-card" aria-labelledby="signin-heading">
      <header className="signin-header">
        <div className="signin-brand">
          <Icon name="science" size="lg" />
          <h1 id="signin-heading" ref={headingRef} tabIndex={-1} className="signin-brand-title">
            HazSheet
          </h1>
        </div>
        <p className="muted-note">Extract, review, and export safety data sheets locally.</p>
      </header>

      {sessionNotice ? (
        <div className="signin-banner signin-banner-warning" role="status">
          <Icon name="schedule" size="sm" />
          <p>{sessionNotice}</p>
        </div>
      ) : null}

      {errorText ? (
        <div className="signin-banner signin-banner-error" role="alert">
          <Icon name="error" size="sm" />
          <p>{errorText}</p>
        </div>
      ) : null}

      <form className="signin-form" onSubmit={handleSubmit} noValidate>
        <FormField
          id="signin-user"
          label="User name"
          value={userName}
          onChange={setUserName}
          autoComplete="username"
          placeholder="Leave empty for owner"
          disabled={submitting}
        />
        <FormField
          id="signin-password"
          label="Password"
          type="password"
          value={password}
          onChange={setPassword}
          autoComplete="current-password"
          required
          disabled={submitting}
        />
        <Button type="submit" variant="primary" className="signin-submit" busy={submitting} disabled={submitting}>
          Sign in
        </Button>
      </form>
      <p className="muted-note">{ADMIN_VIEW_NOTICE}</p>
    </section>
  );
}
