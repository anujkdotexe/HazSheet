export interface StateNoticeProps {
  title: string;
  nextStep: string;
}

export interface ErrorStateProps extends StateNoticeProps {
  message: string;
}

export function LoadingState({ title, nextStep }: StateNoticeProps) {
  return (
    <div className="state-notice" role="status" aria-live="polite">
      <h2>{title}</h2>
      <p className="muted-text">{nextStep}</p>
    </div>
  );
}

export function EmptyState({ title, nextStep }: StateNoticeProps) {
  return (
    <div className="state-notice" role="status">
      <h2>{title}</h2>
      <p className="muted-text">{nextStep}</p>
    </div>
  );
}

export function ErrorState({ title, message, nextStep }: ErrorStateProps) {
  return (
    <div className="state-notice state-notice-error" role="alert">
      <h2>{title}</h2>
      <p>{message}</p>
      <p>{nextStep}</p>
    </div>
  );
}
