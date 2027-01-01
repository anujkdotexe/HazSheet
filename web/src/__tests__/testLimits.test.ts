import { getConfig } from "@testing-library/react";
import { expect, it } from "vitest";

// The default limits (1 s to find, 5 s per test) failed on a slow laptop
it("gives slow machines room to finish", () => {
  expect(getConfig().asyncUtilTimeout).toBeGreaterThanOrEqual(5000);
});
