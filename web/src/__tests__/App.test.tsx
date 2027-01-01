import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { apiClient } from "../api/client";
import { MOCK_META } from "../mocks/meta";

describe("App frame", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState({}, "", "/");
    document.documentElement.setAttribute("data-theme", "light");
  });

  it("renders HazSheet frame and switches themes on root element", async () => {
    vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "tester" });
    vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
    vi.spyOn(apiClient, "getMonthlySpend").mockResolvedValue({
      month: "2026-12",
      spend_usd: 0,
      spend_inr: 0,
      limit_usd: null,
      limit_inr: null,
    });
    const user = userEvent.setup();

    window.history.pushState({}, "", "/runs/new");
    render(<App />);

    await waitFor(() => {
      expect(screen.getByText("HazSheet")).toBeTruthy();
      expect(screen.getByRole("heading", { name: /New Run/i })).toBeTruthy();
    });
    expect(screen.getByRole("button", { name: "Sign out" }).className).toContain("btn-link");

    const displayBtn = screen.getByRole("button", { name: "Display" });
    await user.click(displayBtn);

    await user.click(screen.getByRole("button", { name: "Dark" }));
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");

    await user.click(screen.getByRole("button", { name: "High contrast" }));
    expect(document.documentElement.getAttribute("data-theme")).toBe("high-contrast");
    expect(screen.queryByRole("button", { name: "125%" })).toBeNull();
    expect(screen.queryByRole("button", { name: "150%" })).toBeNull();

    await user.keyboard("{Escape}");
    expect(document.activeElement).toBe(displayBtn);
    expect(screen.queryByRole("button", { name: "Dark" })).toBeNull();
  });
});
