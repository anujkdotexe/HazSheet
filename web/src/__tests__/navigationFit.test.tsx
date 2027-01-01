import { render, screen } from "@testing-library/react";
import { act } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Navigation } from "../components/Navigation";

describe("Navigation that does not fit in one row", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("stays folded when it is measured again", () => {
    // A folded menu is hidden, so it reports no width at all; an open one is wider than its space.
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (this: HTMLElement) {
      return this.closest(".nav-wrap-collapsed") ? 0 : 900;
    });
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (this: HTMLElement) {
      return this.closest(".nav-wrap-collapsed") ? 0 : 300;
    });

    render(
      <MemoryRouter>
        <Navigation items={[{ to: "/", label: "Home" }]} showSkipLink={false} />
      </MemoryRouter>,
    );
    const wrap = screen.getByRole("navigation").parentElement as HTMLElement;
    expect(wrap.className).toContain("nav-wrap-collapsed");

    act(() => {
      window.dispatchEvent(new Event("resize"));
    });

    expect(wrap.className).toContain("nav-wrap-collapsed");
  });
});
