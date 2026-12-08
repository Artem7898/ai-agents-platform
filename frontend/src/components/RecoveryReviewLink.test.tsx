import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { RecoveryReviewLink } from "./RecoveryReviewLink";

describe("external operation navigation", () => {
  it("does not expose a disabled pilot route", () => {
    expect(renderToStaticMarkup(<RecoveryReviewLink enabled={false} />)).toBe(
      "",
    );
  });
  it("opens the server-rendered review screen with a normal navigation", () => {
    const html = renderToStaticMarkup(<RecoveryReviewLink enabled />);
    const wrapper = document.createElement("div");
    wrapper.innerHTML = html;
    const link = wrapper.querySelector("a");
    expect(link?.getAttribute("href")).toBe("/console/side-effects/");
    expect(link?.textContent).toBe("External operations");
  });
});
