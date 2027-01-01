import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { ApiClientError, adminApi, apiClient } from "../api/client";
import type { SettingsResponse, UserRole } from "../api/types";
import { MOCK_META } from "../mocks/meta";
import { ADMIN_VIEW_NOTICE } from "../utils/notices";

function open(path: string, role: UserRole) {
  vi.spyOn(apiClient, "getSession").mockResolvedValue({ user_id: "made-up-person", role });
  vi.spyOn(apiClient, "getMeta").mockResolvedValue(MOCK_META);
  vi.spyOn(apiClient, "listRuns").mockResolvedValue({ runs: [] });
  window.history.pushState({}, "", path);
  render(<App />);
}

const USER_ROW = {
  user_id: "uma",
  role: "user" as const,
  active: true,
  last_signin_at: null,
  files_month: 2,
  spend_month_usd: 0.5,
  spend_month_inr: 40,
  spend_has_unknown: false,
};

const SETTINGS: SettingsResponse = {
  display: { text_size: "small", theme: "light", high_contrast: false },
  model_profile: null,
  default_profile: "gemini",
  default_run_budget_usd: 1,
  monthly_limit_usd: 5,
  stored_monthly_limit_usd: 5,
  env_monthly_limit_usd: null,
  capped_by_env: false,
  monthly_limit_note: null,
  available_profiles: [],
  active_model_name: null,
  has_pricing: false,
  pricing_warning: null,
};

describe("admin screens", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState({}, "", "/");
  });

  it("gives a user no Admin link and no admin page, and asks the server for nothing", async () => {
    const list = vi.spyOn(adminApi, "listUsers");
    open("/admin/users", "user");

    expect(await screen.findByRole("heading", { name: /not found/i })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
    expect(list).not.toHaveBeenCalled();
  });

  it("lists users for an admin and disables one only after confirming", async () => {
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [USER_ROW] });
    const setActive = vi.spyOn(adminApi, "setActive").mockResolvedValue({ user_id: "uma" });
    const user = userEvent.setup();
    open("/admin/users", "admin");

    await user.click(await screen.findByRole("button", { name: "Disable" }));
    expect(screen.getByRole("link", { name: "Admin" })).toBeTruthy();
    expect(setActive).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => expect(setActive).toHaveBeenCalledWith("uma", false));
  });

  it("offers the only active Admin neither Disable nor Make User", async () => {
    const boss = { ...USER_ROW, user_id: "boss", role: "admin" as const };
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [boss, USER_ROW] });
    open("/admin/users", "admin");

    expect(await screen.findAllByRole("button", { name: "Reset password" })).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Make User" })).toBeNull();
    expect(screen.getAllByRole("button", { name: "Disable" })).toHaveLength(1); // the ordinary user
  });

  it("offers both to an Admin when another active Admin exists", async () => {
    const boss = { ...USER_ROW, user_id: "boss", role: "admin" as const };
    vi.spyOn(adminApi, "listUsers").mockResolvedValue({ users: [boss, { ...boss, user_id: "chief" }] });
    open("/admin/users", "admin");

    expect(await screen.findAllByRole("button", { name: "Make User" })).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "Disable" })).toHaveLength(2);
  });

  it("approves a proposed lesson only after confirming", async () => {
    vi.spyOn(adminApi, "listLessons").mockResolvedValue({
      lessons: [
        {
          id: "L-0001",
          version: 1,
          status: "proposed",
          situation: { field: "a", language: null },
          field_label: "Product name",
          what_to_do: "Use the printed product name.",
          example: "Demo Gloss",
          scope: "Demo sheets",
          approver: null,
        },
      ],
    });
    const approve = vi.spyOn(adminApi, "approveLesson").mockRejectedValue(new ApiClientError(400, "Not allowed"));
    const user = userEvent.setup();
    open("/admin/lessons", "admin");

    expect(await screen.findByText("Waiting for approval")).toBeTruthy();
    expect(screen.getByText("Product name, Demo sheets")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Approve" }));
    expect(approve).not.toHaveBeenCalled();
    await user.click(screen.getAllByRole("button", { name: "Approve" }).at(-1) as HTMLElement);
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(approve).toHaveBeenCalledWith("L-0001", 1);
  });

  it("names run actions in words in the activity log", async () => {
    const actions = ["run_started", "run_stop_requested", "run_resumed", "file_rerun"];
    vi.spyOn(adminApi, "getActivity").mockResolvedValue({
      total: actions.length,
      entries: actions.map((action, index) => ({
        entry_id: index + 1,
        at: "2026-01-02T10:00:00+00:00",
        actor: "uma",
        action,
        target_user: null,
        run_id: null,
        record_id: null,
        file_id: null,
        detail: null,
      })),
    });
    open("/admin/activity", "admin");

    for (const label of ["Run started", "Run stop requested", "Run resumed", "File run again"]) {
      expect((await screen.findAllByText(label)).length).toBeGreaterThan(0);
    }
    for (const action of actions) {
      expect(screen.queryByText(action)).toBeNull();
    }
  });

  it("shows a user the shared limits read only, and an admin can save them", async () => {
    vi.spyOn(apiClient, "getSettings").mockResolvedValue(SETTINGS);
    open("/settings", "user");

    const limit = (await screen.findByLabelText("Monthly spending limit (USD)")) as HTMLInputElement;
    expect(limit.disabled).toBe(true);
    expect((screen.getByLabelText("Default run limit (USD)") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByLabelText("Model profile") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.queryByRole("button", { name: "Save settings" })).toBeNull();
    cleanup();

    open("/settings", "admin");
    expect(await screen.findByRole("button", { name: "Save settings" })).toBeTruthy();
    expect((screen.getByLabelText("Monthly spending limit (USD)") as HTMLInputElement).disabled).toBe(false);
  });

  it("tells people at sign in that an administrator can read their files", async () => {
    vi.spyOn(apiClient, "getSession").mockRejectedValue(new Error("signed out"));
    const signIn = vi.spyOn(apiClient, "signIn").mockRejectedValue(new Error("refused"));
    const user = userEvent.setup();
    window.history.pushState({}, "", "/signin");
    render(<App />);

    expect(await screen.findByText(ADMIN_VIEW_NOTICE)).toBeTruthy();
    await user.type(screen.getByLabelText("User name"), "uma");
    await user.type(screen.getByLabelText("Password"), "made-up-password");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(signIn).toHaveBeenCalledWith("made-up-password", "uma");
  });
});
