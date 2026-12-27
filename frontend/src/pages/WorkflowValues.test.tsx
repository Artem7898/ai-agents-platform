import { expect, it } from "vitest";
import { parseAdvanced, validateDraft } from "./Workflows";
import { duration } from "../lib/format";

const draft: Parameters<typeof validateDraft>[0] = {
  name: "Route by reference",
  version: 1,
  nodes: [],
  edges: [],
  limits: {},
  output_node_id: "route",
};
function condition(value: string, path = "input.ref") {
  return `{"nodes":[{"id":"route","kind":"condition","config":{"condition":{"path":"${path}","op":"eq","value":${value}}}}]}`;
}

it.each([
  "9007199254740993",
  "-9007199254740993",
  "[9007199254740993]",
  "1e20",
])("rejects unsafe integer literals before submitting %s", (value) => {
  expect(() => parseAdvanced(condition(value), draft)).toThrow(/quoted string/);
});
it("prevents re-saving an already rounded definition from the API", () => {
  const fromServer = { ...draft, ...JSON.parse(condition("9007199254740993")) };
  expect(validateDraft(fromServer)).toMatch(/quoted string/);
});
it.each([
  "9007199254740991",
  "-9007199254740991",
  '"9007199254740993"',
  "0.25",
])("retains a supported operand exactly (%s)", (value) => {
  const raw = condition(value);
  const next = parseAdvanced(raw, draft);
  expect(JSON.stringify({ nodes: next.nodes })).toBe(raw);
});
it("uses Unicode code points and keeps the actual lookup key unchanged", () => {
  const path = "input.краи\u0306";
  const flow = parseAdvanced(condition("1", path), {
    ...draft,
    name: "📋".repeat(256),
  });
  expect(flow.nodes[0].config.condition).toMatchObject({ path });
  expect(validateDraft({ ...flow, name: flow.name + "x" })).toMatch(/256/);
  expect(() =>
    parseAdvanced(condition("1", "𐐀".repeat(256)), draft),
  ).not.toThrow();
  expect(() => parseAdvanced(condition("1", "𐐀".repeat(257)), draft)).toThrow(
    /path/,
  );
  expect(() => parseAdvanced(condition("1", "input..ref"), draft)).toThrow(
    /path/,
  );
});
it.each(["en", "es", "ru"])(
  "normalizes rounded seconds before formatting in %s",
  (locale) => {
    for (const end of [60, 120, 3600]) {
      expect(duration(end - 0.2, locale)).toBe(duration(end, locale));
      expect(duration(end - 0.6, locale)).toBe(duration(end - 1, locale));
    }
    expect(duration(null, locale)).toBe("—");
    expect(duration(-2, locale)).toBe(duration(0, locale));
  },
);
