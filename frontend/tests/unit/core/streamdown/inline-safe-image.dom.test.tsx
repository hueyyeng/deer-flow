import { afterEach, expect, test } from "@rstest/core";
import { cleanup, render } from "@testing-library/react";

import { SafeStreamdown } from "@/core/streamdown/components";

afterEach(() => {
  cleanup();
});

test("SafeStreamdown renders markdown images without block elements inside <p>", () => {
  const { container } = render(
    <SafeStreamdown>
      {"![PS1 chipset diagram](/api/threads/t1/artifacts/mnt/user-data/outputs/diagram.png)"}
    </SafeStreamdown>,
  );

  const img = container.querySelector("img");
  expect(img).not.toBeNull();
  expect(img?.getAttribute("src")).toBe(
    "/api/threads/t1/artifacts/mnt/user-data/outputs/diagram.png",
  );
  expect(container.querySelectorAll("p div")).toHaveLength(0);
  expect(container.querySelector('[data-streamdown="image-wrapper"]')).toBeNull();
});
