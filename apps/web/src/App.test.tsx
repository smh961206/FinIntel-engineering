import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { App } from "./App";

describe("App", () => {
  it("renders the foundation shell without claiming product functionality", () => {
    const markup = renderToStaticMarkup(<App />);

    expect(markup).toContain("<h1>FinIntel</h1>");
    expect(markup).toContain("业务功能尚未实现");
  });
});
