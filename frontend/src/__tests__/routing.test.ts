import { describe, expect, it } from "vitest";
import fixtures from "../../../shared/parity-fixtures.json";
import { resolveRoute, landingPage, splitAnswers, hasPages } from "../routing";
import type { Definition } from "../types";

const routeDefs = fixtures.routeDefinitions as unknown as Record<string, Definition>;
const routeCases = fixtures.routeCases as unknown as { definition: string; answers: Record<string, unknown>; pages: string[] }[];

describe("routing parity with backend", () => {
  it("has routing fixtures", () => {
    expect(routeCases.length).toBeGreaterThan(50);
  });

  routeCases.forEach((c, i) => {
    it(`route case #${i} (${c.definition})`, () => {
      const def = routeDefs[c.definition];
      const r = resolveRoute(def, c.answers);
      expect(r.pages).toEqual(c.pages);
      expect(r.pages[0]).toBe(def.entryPageId);
      expect(r.pages[r.pages.length - 1]).toBe(def.submitPageId);
    });
  });
});

describe("wizard routing behaviours", () => {
  const def = routeDefs["wizard"];
  it("person branch skips the handler page", () => {
    const r = resolveRoute(def, { applicant_type: "person", person_name: "N", person_id: "I" });
    expect(r.pages).toEqual(["p_intro", "p_person", "p_confirm", "p_submit"]);
    expect(r.pages).not.toContain("p_handler");
    expect(r.steps[0].via).toBe("to_person");
  });

  it("org branch goes through the handler page", () => {
    const r = resolveRoute(def, { applicant_type: "org", org_name: "O", org_code: "C", handler_name: "H", handler_phone: "P" });
    expect(r.pages).toEqual(["p_intro", "p_org", "p_handler", "p_confirm", "p_submit"]);
    expect(r.steps[0].via).toBe("to_org");
  });

  it("switching org→person drops the handler answers from the active set", () => {
    const answers = {
      applicant_type: "person", person_name: "N", person_id: "I",
      handler_name: "H", handler_phone: "P",
    };
    const r = resolveRoute(def, answers);
    expect(r.pages).not.toContain("p_handler");
    const { active, stashed } = splitAnswers(def, answers, r);
    expect(stashed).toHaveProperty("handler_name");
    expect(stashed).toHaveProperty("handler_phone");
    expect(active).not.toHaveProperty("handler_name");
  });

  it("landing falls to the earliest page that needs refilling when the current page leaves the route", () => {
    // Filler was on p_handler (org branch).  Switching to person removes it.
    const answers = { applicant_type: "person", person_name: "N", person_id: "I" };
    const r = resolveRoute(def, answers);
    const landing = landingPage(def, r, "p_handler");
    // person_name/person_id are filled, so no refill is needed -> resume at submit.
    expect(landing.page).toBe("p_submit");
    // Where person fields are still empty, it lands on p_person.
    const r2 = resolveRoute(def, { applicant_type: "person" });
    const landing2 = landingPage(def, r2, "p_handler");
    expect(landing2.page).toBe("p_person");
    expect(landing2.reason).toBe("earliest_refill");
  });

  it("twenty-page wizard: editing page 2 vs the last page changes reroute scope", () => {
    const twenty = routeDefs["twenty"];
    const filler = Object.fromEntries(twenty.fields.filter((f) => f.id.endsWith("_v")).map((f) => [f.id, "x"]));
    const ans = { ...filler, p2_mode: "full", p18_shortcut: false };
    const full = resolveRoute(twenty, ans);
    expect(full.pages).toContain("w03");
    expect(full.pages).toContain("w19");

    // Edit the last page (page 18's shortcut): reuse the long prefix.
    const lastEdit = { ...ans, p18_shortcut: true };
    const incLast = resolveRoute(twenty, lastEdit, { mode: "incremental", previousPath: full.pages, changedFieldIds: ["p18_shortcut"] });
    expect(incLast.pages).toEqual(resolveRoute(twenty, lastEdit).pages);
    expect(incLast.pages).not.toContain("w19");
    expect(incLast.stats.reusedEdges).toBeGreaterThan(10);

    // Edit page 2: the suffix must be recomputed from the entry side.
    const earlyEdit = { ...ans, p2_mode: "skip" };
    const incEarly = resolveRoute(twenty, earlyEdit, { mode: "incremental", previousPath: full.pages, changedFieldIds: ["p2_mode"] });
    expect(incEarly.pages).toEqual(resolveRoute(twenty, earlyEdit).pages);
    expect(incEarly.pages).not.toContain("w03");
    expect(incEarly.stats.reevaluatedEdges).toBeGreaterThan(incLast.stats.reevaluatedEdges);

    // Both organisations agree on the same legal sequence.
    expect(incEarly.pages).toEqual(resolveRoute(twenty, earlyEdit).pages);
    expect(incLast.pages).toEqual(resolveRoute(twenty, lastEdit).pages);
  });

  it("detects paged definitions", () => {
    expect(hasPages(def)).toBe(true);
    expect(hasPages({ schemaVersion: 1, fields: [] })).toBe(false);
  });
});
