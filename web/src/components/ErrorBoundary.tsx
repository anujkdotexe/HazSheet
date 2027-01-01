import { Component, type ReactNode } from "react";
import { Button } from "./Button";
import { Card } from "./Card";
import { FormActions } from "./FormActions";
import { LinkButton } from "./LinkButton";

export interface ErrorBoundaryProps {
  resetKey: string;
  onReload?: () => void;
  children: ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
}

const CHUNK_ERROR_RE =
  /ChunkLoadError|Loading chunk [\d]+ failed|Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module/i;

function isChunkLoadError(error: unknown): boolean {
  if (!error) {
    return false;
  }
  const message = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
  return CHUNK_ERROR_RE.test(message);
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps): void {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  private handleReload = () => {
    if (this.props.onReload) {
      this.props.onReload();
      return;
    }
    window.location.reload();
  };

  render(): ReactNode {
    if (!this.state.error) {
      return this.props.children;
    }

    const chunkError = isChunkLoadError(this.state.error);
    return (
      <Card variant="summary" className="upload-stack" role="alert" aria-live="assertive">
        <h1>{chunkError ? "The app was updated. Reload the page." : "Something went wrong on this page."}</h1>
        <p className="muted-note">
          {chunkError
            ? "A newer version of the app is available on the server."
            : "Try reloading the page or returning to Home."}
        </p>
        <FormActions>
          <Button type="button" variant="primary" onClick={this.handleReload}>
            Reload
          </Button>
          {!chunkError ? (
            <LinkButton to="/">Home</LinkButton>
          ) : null}
        </FormActions>
      </Card>
    );
  }
}
