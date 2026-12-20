import { describe, expect, it } from "vitest";
import { renderMarkdown } from "../src/markdown.ts";

function render(source: string): HTMLElement {
  const host = document.createElement("div");
  host.appendChild(renderMarkdown(source));
  return host;
}

describe("renderMarkdown", () => {
  it("renders headings, lists, quotes, code and inline formatting", () => {
    const host = render([
      "# Title",
      "",
      "Some **bold** and *em* plus `code`.",
      "",
      "- one",
      "- two",
      "",
      "1. first",
      "2. second",
      "",
      "> quoted",
      "",
      "---",
    ].join("\n"));
    expect(host.querySelector("h3")?.textContent).toBe("Title");
    expect(host.querySelector("strong")?.textContent).toBe("bold");
    expect(host.querySelector("em")?.textContent).toBe("em");
    expect(host.querySelector("code.inline-code")?.textContent).toBe("code");
    expect([...host.querySelectorAll("ul li")].map((li) => li.textContent)).toEqual(["one", "two"]);
    expect([...host.querySelectorAll("ol li")].map((li) => li.textContent)).toEqual(["first", "second"]);
    expect(host.querySelector("blockquote")?.textContent).toBe("quoted");
    expect(host.querySelector("hr")).not.toBeNull();
  });

  it("never interprets raw HTML and only links http(s) URLs", () => {
    const host = render('<script>alert(1)</script> [click](javascript:alert(1)) [docs](https://example.com/docs)');
    expect(host.querySelector("script")).toBeNull();
    expect(host.textContent).toContain("<script>alert(1)</script>");
    const links = [...host.querySelectorAll("a")];
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("https://example.com/docs");
    expect(links[0].getAttribute("rel")).toBe("noopener noreferrer");
    expect(host.textContent).toContain("javascript:alert(1)");
  });

  it("renders fenced code blocks with a language label and copy button", () => {
    const host = render("before\n```ts\nconst x = 1 < 2;\n```\nafter");
    const block = host.querySelector(".code-block");
    expect(block).not.toBeNull();
    expect(block?.querySelector(".code-lang")?.textContent).toBe("ts");
    expect(block?.querySelector("pre code")?.textContent).toBe("const x = 1 < 2;");
    expect(block?.querySelector("button.copy-btn")?.getAttribute("aria-label")).toBe("Copy code block");
    expect(host.querySelectorAll("p").length).toBe(2);
  });

  it("keeps underscore words intact and handles unclosed fences", () => {
    const host = render("snake_case_name stays intact");
    expect(host.querySelector("em")).toBeNull();
    expect(host.textContent).toBe("snake_case_name stays intact");
    const fence = render("```\nunclosed code");
    expect(fence.querySelector("pre code")?.textContent).toBe("unclosed code");
  });
});
