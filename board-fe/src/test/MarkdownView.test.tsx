import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MarkdownView } from "../components/MarkdownView";

describe("MarkdownView raw HTML disabled", () => {
  it("renders markdown headings and lists", () => {
    const { container } = render(
      <MarkdownView text={"# Title\n\n- one\n- two"} />,
    );
    expect(container.querySelector("h1")?.textContent).toBe("Title");
    expect(container.querySelectorAll("li").length).toBe(2);
  });

  it("does not execute or render raw HTML from hostile markdown", () => {
    const hostile = [
      "<script>alert('xss')</script>",
      '<img src="x" onerror="alert(1)">',
      "[click](javascript:alert(1))",
      "<iframe src=\"https://evil.example\"></iframe>",
    ].join("\n\n");
    const { container } = render(<MarkdownView text={hostile} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("iframe")).toBeNull();
    const link = container.querySelector("a");
    if (link) {
      expect(link.getAttribute("href") ?? "").not.toMatch(/^\s*javascript:/i);
    }
  });
});