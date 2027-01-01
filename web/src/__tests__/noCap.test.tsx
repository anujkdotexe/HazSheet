import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { NoCapCheckbox } from "../components/NoCapCheckbox";
import * as appSession from "../state/useAppSession";

function open(role: "admin" | "user") {
  vi.spyOn(appSession, "useAppSession").mockReturnValue({
    session: { user_id: "made-up-person", role },
  } as ReturnType<typeof appSession.useAppSession>);
  render(<NoCapCheckbox checked={false} onChange={() => {}} />);
}

describe("Running without a spending limit", () => {
  it("offers it to an Admin", () => {
    open("admin");
    expect(screen.getByLabelText("Start without a limit")).toBeTruthy();
  });

  it("tells a User to set a limit instead", () => {
    open("user");
    expect(screen.queryByLabelText("Start without a limit")).toBeNull();
    expect(screen.getByText(/A spending limit is needed/)).toBeTruthy();
  });
});
