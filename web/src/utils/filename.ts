const FORMAT_AND_CONTROL_RE = /[\p{Cf}\p{Cc}]/gu;

/** Strip Unicode format (bidi, zero-width) and control characters from a filename before display. */
export function cleanDisplayName(name: string | null | undefined): string {
  if (!name) {
    return "";
  }
  return String(name).replace(FORMAT_AND_CONTROL_RE, "");
}

/** Truncate long cleaned filenames visibly while preserving the full name for tooltips/labels. */
export function truncateDisplayName(cleanedName: string | null | undefined, maxLength = 80): string {
  if (!cleanedName) {
    return "";
  }
  if (cleanedName.length <= maxLength) {
    return cleanedName;
  }
  return `${cleanedName.slice(0, maxLength - 3)}...`;
}
