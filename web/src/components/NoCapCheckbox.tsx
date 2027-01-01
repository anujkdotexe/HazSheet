import { useAppSession } from "../state/useAppSession";

export interface NoCapCheckboxProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
}

/** Explicit confirmation that a run starts without a spending cap. Only an Admin is offered it. */
export function NoCapCheckbox({ checked, onChange }: NoCapCheckboxProps) {
  const { session } = useAppSession();
  if (session?.role === "user") {
    return <p role="note">A spending limit is needed. Enter one, or ask an Admin to set a default in Settings.</p>;
  }
  return (
    <label className="checkbox-row">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>Start without a limit</span>
    </label>
  );
}
