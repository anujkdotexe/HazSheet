import type { ChangeEvent, ReactNode, RefObject } from "react";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface FormFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  as?: "input" | "select" | "textarea";
  type?: "text" | "password" | "number" | "date";
  options?: ReadonlyArray<SelectOption>;
  children?: ReactNode;
  rows?: number;
  placeholder?: string;
  helpText?: string;
  errorText?: string;
  required?: boolean;
  disabled?: boolean;
  autoComplete?: string;
  fieldClassName?: string;
  inputClassName?: string;
  ariaLabel?: string;
  autoFocus?: boolean;
  textareaRef?: RefObject<HTMLTextAreaElement | null>;
}

export function FormField({
  id,
  label,
  value,
  onChange,
  as = "input",
  type = "text",
  options,
  children,
  rows = 3,
  placeholder,
  helpText,
  errorText,
  required = false,
  disabled = false,
  autoComplete,
  fieldClassName = "form-field",
  inputClassName = "form-input",
  ariaLabel,
  autoFocus = false,
  textareaRef,
}: FormFieldProps) {
  const helpId = helpText ? `${id}-help` : undefined;
  const errorId = errorText ? `${id}-error` : undefined;
  const describedBy = [helpId, errorId].filter(Boolean).join(" ") || undefined;

  function handleChange(event: ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) {
    onChange(event.target.value);
  }

  return (
    <div className={fieldClassName}>
      <label className="form-label" htmlFor={id}>
        {label}
      </label>
      {as === "select" ? (
        <select
          autoFocus={autoFocus}
          id={id}
          className={inputClassName}
          value={value}
          onChange={handleChange}
          required={required}
          disabled={disabled}
          aria-label={ariaLabel}
          aria-invalid={errorText ? "true" : undefined}
          aria-describedby={describedBy}
        >
          {options
            ? options.map((opt) => (
                <option key={opt.value} value={opt.value} disabled={opt.disabled}>
                  {opt.label}
                </option>
              ))
            : children}
        </select>
      ) : as === "textarea" ? (
        <textarea
          autoFocus={autoFocus}
          ref={textareaRef}
          id={id}
          className={inputClassName}
          value={value}
          rows={rows}
          placeholder={placeholder}
          onChange={handleChange}
          required={required}
          disabled={disabled}
          aria-label={ariaLabel}
          aria-invalid={errorText ? "true" : undefined}
          aria-describedby={describedBy}
        />
      ) : (
        <input
          autoFocus={autoFocus}
          id={id}
          className={inputClassName}
          type={type}
          value={value}
          placeholder={placeholder}
          onChange={handleChange}
          required={required}
          disabled={disabled}
          autoComplete={autoComplete}
          aria-invalid={errorText ? "true" : undefined}
          aria-describedby={describedBy}
        />
      )}
      {helpText ? (
        <span id={helpId} className="form-help">
          {helpText}
        </span>
      ) : null}
      {errorText ? (
        <span id={errorId} className="form-error" role="alert">
          {errorText}
        </span>
      ) : null}
    </div>
  );
}
