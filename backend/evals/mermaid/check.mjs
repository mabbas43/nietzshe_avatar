// Reads a JSON array of Mermaid sources on stdin, prints a JSON array of
// {ok, error} results. mermaid.parse needs a DOM, so jsdom provides one.
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>");
globalThis.window = dom.window;
globalThis.document = dom.window.document;
const { default: mermaid } = await import("mermaid");
mermaid.initialize({ startOnLoad: false });

let input = "";
for await (const chunk of process.stdin) input += chunk;

const results = [];
for (const source of JSON.parse(input)) {
  try {
    await mermaid.parse(source);
    results.push({ ok: true, error: null });
  } catch (err) {
    results.push({ ok: false, error: String(err?.message ?? err).split("\n").slice(0, 3).join(" ") });
  }
}
process.stdout.write(JSON.stringify(results));
