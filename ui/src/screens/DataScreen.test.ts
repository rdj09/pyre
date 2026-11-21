import { describe, expect, it } from "vitest";
import type { Grid } from "../lib/api";
import { patchGrid } from "./DataScreen";

const grid: Grid = {
  entity: "claims", view: "by_claim", data_key: "k", editable: true,
  columns: [
    { key: "claim_id", label: "Claim", kind: "text", editable: false, level: "key", width: 100 },
    { key: "status", label: "Status", kind: "text", editable: true, level: "claim", width: 100 },
    { key: "cumulative_incurred", label: "Incurred", kind: "amount", editable: true, level: "row", width: 100 },
  ],
  rows: [{
    key: "C1|24", values: { claim_id: "C1", status: "Open", cumulative_incurred: 200 }, edited: {},
    children: [
      { key: "C1|12", values: { claim_id: "C1", status: "Open", cumulative_incurred: 100 }, edited: {} },
      { key: "C1|24", values: { claim_id: "C1", status: "Open", cumulative_incurred: 200 }, edited: {} },
    ],
  }],
};

describe("patchGrid", () => {
  it("sets a row-level value on that development point only", () => {
    const out = patchGrid(grid, "C1|24", "cumulative_incurred", 300);
    expect(out.rows[0].values.cumulative_incurred).toBe(300);
    expect(out.rows[0].edited.cumulative_incurred.original).toBe(200);
    expect(out.rows[0].children![0].values.cumulative_incurred).toBe(100);
    expect(out.rows[0].children![1].values.cumulative_incurred).toBe(300);
  });

  it("sets a claim-level value on every row of the claim", () => {
    const out = patchGrid(grid, "C1|24", "status", "Closed");
    expect(out.rows[0].children!.map((r) => r.values.status)).toEqual(["Closed", "Closed"]);
    expect(grid.rows[0].values.status).toBe("Open"); // the original grid is untouched
  });
});
