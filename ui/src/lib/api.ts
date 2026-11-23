import type { ChartSpec, ChartTable } from "../components/Chart";

// Types and calls for the local API (app/api/service.py, app/api/server.py).

export type CalcState = "fresh" | "updating" | "failed" | "idle";

export interface Figure {
  key: string;
  label: string;
  unit: "amount" | "percent";
  model: string;
  value: number | null;
  state: CalcState;
  badge: string;
}

export interface LayerSummary {
  id: number;
  name: string;
  shorthand: string;
  figures: Figure[];
}

export interface Layer {
  id: number;
  name: string;
  type: string;
  type_label: string;
  attachment: number;
  limit: number;
  aggregate_limit: number;
  reinstatements: number;
  shorthand: string;
}

export interface ProjectInfo {
  name: string;
  path: string;
  cursor: number;
  edits: number;
  can_undo: boolean;
  can_redo: boolean;
  undo_label: string | null;
  redo_label: string | null;
  version: { id: number; label: string; final: boolean } | null;
  versions: number;
  lock_warning: string | null;
}

export interface ModelInfo {
  title: string;
  notes: string[];
  state: CalcState;
  badge: string;
  progress: { done: number; total: number } | null;
  message: string;
}

export interface Snapshot {
  rev: number;
  message: { kind: string; text: string; locked?: string } | null;
  project: ProjectInfo | null;
  contract: {
    id: string;
    description: string;
    cedent: string;
    inception: string | null;
    expiration: string | null;
    trigger: string;
  } | null;
  layers: Layer[];
  summary: {
    layers: LayerSummary[];
    programme: { required_premium: number | null; state: CalcState; badge: string };
  };
  models: Record<string, ModelInfo>;
  data: {
    claims: {
      count: number;
      rows: number;
      open: number;
      years: number[];
      incurred: number;
      largest: number;
    } | null;
    exposures: { count: number; years: number[]; value: number } | null;
    edits: Record<string, number>;
    keys: Record<string, string | null>;
  };
  ready: boolean;
  calc: {
    busy: boolean;
    updating: string[];
    progress: { done: number; total: number } | null;
    error: string | null;
  };
  currency: string;
  version: string;
}

export type ColumnKind = "text" | "amount" | "int" | "date" | "bool" | "enum";

export interface Column {
  key: string;
  label: string;
  kind: ColumnKind;
  editable: boolean;
  level: "key" | "row" | "claim";
  width: number;
  options?: string[];
}

export interface EditMark {
  original: unknown;
  by: string;
  at: string;
  seq: number;
}

export interface GridRow {
  key: string;
  values: Record<string, unknown>;
  edited: Record<string, EditMark>;
  children?: GridRow[];
  history_edited?: string[];
}

export interface Grid {
  entity: "claims" | "exposures";
  view: "by_claim" | "by_row";
  columns: Column[];
  rows: GridRow[];
  data_key: string | null;
  editable: boolean;
}

interface RawRow {
  key: string;
  v: unknown[];
  edited: Record<string, EditMark>;
  children?: RawRow[];
  history_edited?: string[];
}

/** The API sends rows as value arrays in column order (compact); the grid reads them by
 * column key. */
function expand(raw: Omit<Grid, "rows"> & { rows: RawRow[] }): Grid {
  const keys = raw.columns.map((c) => c.key);
  const row = (r: RawRow): GridRow => {
    const values: Record<string, unknown> = {};
    keys.forEach((k, i) => { values[k] = r.v[i]; });
    return {
      key: r.key, values, edited: r.edited, history_edited: r.history_edited,
      children: r.children?.map(row),
    };
  };
  return { ...raw, rows: raw.rows.map(row) };
}

export interface Change {
  seq: number;
  ts: string;
  user: string;
  kind: string;
  entity: string;
  record_key: string;
  field: string;
  original: string;
  before: string;
  after: string;
  status: "active" | "undone" | "reverted" | "superseded" | string;
  field_label: string;
  record_label: string;
}

export interface CellHistory {
  entity: string;
  key: string;
  field: string;
  original: unknown;
  current: unknown;
  history: { seq: number; ts: string; user: string; kind: string; value: unknown }[];
}

export interface RecentProject {
  path: string;
  name: string;
  folder: string;
  modified: string | null;
  open: boolean;
}

export class ApiError extends Error {
  status: number;
  detail: Record<string, unknown>;
  constructor(message: string, status: number, detail: Record<string, unknown> = {}) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(method: "GET" | "POST", path: string, body?: unknown,
                          signal?: AbortSignal): Promise<T> {
  let response: Response;
  const raw = body instanceof Blob;  // a file to import, sent as it is
  try {
    response = await fetch(path, {
      method,
      signal,
      headers: method === "POST"
        ? { "Content-Type": raw ? "application/octet-stream" : "application/json", "X-Freyja": "1" }
        : undefined,
      body: method === "POST" ? (raw ? body : JSON.stringify(body ?? {})) : undefined,
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError("Freyja is not responding. Check that the app is still running.", 0);
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const detail = (payload ?? {}) as Record<string, unknown>;
    const message = typeof detail.error === "string"
      ? detail.error
      : `The request failed (${response.status}).`;
    throw new ApiError(message, response.status, detail);
  }
  return payload as T;
}

export const api = {
  state: (after?: number, signal?: AbortSignal) =>
    request<Snapshot>("GET", after === undefined ? "/api/state" : `/api/state?after=${after}`,
      undefined, signal),
  recent: () => request<RecentProject[]>("GET", "/api/projects/recent"),
  createProject: (name: string, folder?: string) =>
    request<Snapshot>("POST", "/api/projects/create", { name, folder }),
  openProject: (path: string, force = false) =>
    request<Snapshot>("POST", "/api/projects/open", { path, force }),
  openDemo: () => request<Snapshot>("POST", "/api/projects/demo"),
  closeProject: () => request<Snapshot>("POST", "/api/projects/close"),
  grid: async (entity: string, view: string) =>
    expand(await request<Omit<Grid, "rows"> & { rows: RawRow[] }>("GET",
      `/api/grid/${entity}?view=${view}`)),
  setCell: (entity: string, key: string, field: string, value: unknown) =>
    request<{ changed: boolean; state: Snapshot }>("POST", "/api/cell",
      { entity, key, field, value }),
  setCells: (entity: string, cells: { key: string; field: string; value: unknown }[]) =>
    request<{ changed: number; state: Snapshot }>("POST", "/api/cells", { entity, cells }),
  revertCell: (entity: string, key: string, field: string) =>
    request<{ changed: boolean; state: Snapshot }>("POST", "/api/cell/revert",
      { entity, key, field }),
  revertAll: (entity?: string) =>
    request<{ changed: boolean; state: Snapshot }>("POST", "/api/revert-all", { entity }),
  undo: () => request<{ done: string; state: Snapshot }>("POST", "/api/undo"),
  redo: () => request<{ done: string; state: Snapshot }>("POST", "/api/redo"),
  recalculate: () => request<Snapshot>("POST", "/api/recalculate"),
  changes: (limit = 200) => request<Change[]>("GET", `/api/changes?limit=${limit}`),
  cellHistory: (entity: string, key: string, field: string) =>
    request<CellHistory>("GET",
      `/api/cell/history?entity=${encodeURIComponent(entity)}&key=${encodeURIComponent(key)}` +
      `&field=${encodeURIComponent(field)}`),
};

// -- forms: contract, layers, model settings ---------------------------------------------

export type FieldKind =
  | "text" | "amount" | "percent" | "integer" | "number" | "date" | "select" | "bool"
  | "rates" | "fx" | "multi" | "year";

export interface FieldOption {
  value: string | number | boolean;
  label: string;
  help?: string;
}

export interface FormField {
  key: string;
  label: string;
  kind: FieldKind;
  group?: string;
  help?: string;
  required?: boolean;
  value: unknown;
  options?: FieldOption[];
  applies?: boolean;
  reason?: string;
  maximum?: number | null;
  minimum?: number | null;
  unit?: string;
  edited?: { original: unknown; by?: string; at?: string } | null;
  /** Year lists and per-year values: the years to offer. */
  years?: number[];
  placeholder?: string;
  /** A number shown without grouping (a seed). */
  plain?: boolean;
}

export interface LayerDetail {
  id: number;
  name: string;
  type: string;
  type_label: string;
  added: boolean;
  fields: FormField[];
  unused: string[];
  warnings: string[];
  capacity: number | null;
}

export interface ContractDetail {
  contract: { fields: FormField[]; warnings: string[] } | null;
  new_contract: { fields: FormField[]; warnings: string[] } | null;
  layers: LayerDetail[];
  removed: { id: number; name: string; by: string; at: string }[];
  tower: string[];
  types: FieldOption[];
  suggested: Record<string, unknown>;
  new_layer: Record<string, FormField[]>;
  setup: boolean;
  currency: string;
}

type Saved = { changed: boolean; state: Snapshot };

export const forms = {
  contract: () => request<ContractDetail>("GET", "/api/contract"),
  createContract: (values: Record<string, unknown>) =>
    request<Saved>("POST", "/api/contract", { values }),
  setContractField: (field: string, value: unknown) =>
    request<Saved>("POST", "/api/contract", { field, value }),
  setLayerField: (id: number, field: string, value: unknown) =>
    request<Saved>("POST", "/api/layers/set", { id, field, value }),
  setLayerFields: (id: number, values: Record<string, unknown>) =>
    request<Saved>("POST", "/api/layers/set", { id, values }),
  addLayer: (values: Record<string, unknown>) =>
    request<Saved & { id: number }>("POST", "/api/layers/add", { values }),
  removeLayer: (id: number) => request<Saved>("POST", "/api/layers/remove", { id }),
  revert: (entity: string, key: string, field: string) =>
    request<Saved>("POST", "/api/cell/revert", { entity, key, field }),
  /** A removed layer back, as it was (reverts the removal). */
  restoreLayer: (id: number) =>
    request<Saved>("POST", "/api/cell/revert", { entity: "layers", key: String(id), field: "__removed__" }),
};

// -- model screens -------------------------------------------------------------------------

export interface HeadlineFigure { key: string; label: string; unit: string; value: number | string }

export interface YearTable {
  columns: { key: string; label: string; kind: string; options?: FieldOption[] }[];
  results: { key: string; label: string; kind: string }[];
  rows: {
    year: number;
    values: Record<string, unknown>;
    own: string[];
    disabled: string[];
    results: Record<string, number | null> | null;
  }[];
}

export interface ModelPage {
  key: string;
  title: string;
  intro: string;
  status: { state: CalcState; badge: string; progress: { done: number; total: number } | null; message: string };
  ready: boolean;
  settings: FormField[];
  headline: HeadlineFigure[];
  notes: string[];
  charts: ChartSpec[];
  tables: { key: string; title: string; table: ChartTable }[];
  frozen: boolean;
  years?: YearTable;
  layer?: string | null;
  running?: { layer: string; mean: number | null; std_error: number | null; p99: number | null }[] | null;
}

export const models = {
  page: (model: string) => request<ModelPage>("GET", `/api/models/${model}`),
  charts: (page: string) => request<{ charts: ChartSpec[] }>("GET", `/api/charts/${page}`),
  set: (model: string, key: string, value: unknown) =>
    request<Saved>("POST", `/api/models/${model}/settings`, { key, value }),
  reset: (model: string, key?: string) =>
    request<Saved>("POST", `/api/models/${model}/reset`, key ? { key } : {}),
  setYear: (year: number, column: string, value: unknown) =>
    request<Saved>("POST", "/api/models/burn_cost/year", { year, column, value }),
};

// -- versions, compare, report, notes ------------------------------------------------------

export interface VersionRow {
  id: number;
  label: string;
  final: boolean;
  parent: { id: number; label: string } | null;
  created_at: string;
  created_by: string;
  edits: number;
  settings: number;
  models: string[];
  pending: string[];
  notes: boolean;
  folder: string | null;
  current: boolean;
  headline: HeadlineFigure[];
}

export interface VersionList {
  versions: VersionRow[];
  saving: { id: number; text: string; done: boolean; ok: boolean }[];
  ready: boolean;
  folder: string;
  working: { edits: number; from: number | null };
}

export interface VersionChange {
  entity: string; record: string; field: string; before: string; after: string; by: string; at: string;
}

export interface Comparison {
  a: { key: string; label: string; updating: string[] };
  b: { key: string; label: string; updating: string[] };
  options: { value: string; label: string }[];
  figures: { key: string; model: string; label: string; unit: string; a: number | null; b: number | null;
    change: number | null; change_pct: number | null }[];
  inputs: { label: string; unit: string; a: number; b: number }[];
  layers: { layer: string; field: string; a: string; b: string }[];
  contract: { field: string; a: string; b: string }[];
  layers_added: string[];
  layers_removed: string[];
  results: { layer: string; year: number; a: number | null; b: number | null; lr_a: number | null; lr_b: number | null }[];
  notes: string[];
}

export interface NoteSection {
  key: string;
  title: string;
  placeholder: string;
  markdown: string;
  html: string;
  edited_at: string | null;
  edited_by: string | null;
}

export const versions = {
  list: () => request<VersionList>("GET", "/api/versions"),
  detail: (id: number) => request<{ id: number; changes: VersionChange[] }>("GET", `/api/versions/${id}`),
  save: (label: string, final: boolean) =>
    request<{ id: number; text: string; state: Snapshot }>("POST", "/api/versions/save", { label, final }),
  restore: (id: number) => request<{ problems: string[]; state: Snapshot }>("POST", "/api/versions/restore", { id }),
  copy: (id: number, label = "") => request<{ id: number; state: Snapshot }>("POST", "/api/versions/copy", { id, label }),
  final: (id: number, final: boolean) => request<{ state: Snapshot }>("POST", "/api/versions/final", { id, final }),
  compare: (a: string, b: string) =>
    request<Comparison>("GET", `/api/compare?a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`),
  report: () => request<{ provisional: boolean; html: string; xlsx: string; updating: string[] }>("GET", "/api/report"),
};

export const notes = {
  all: () => request<{ sections: NoteSection[] }>("GET", "/api/notes"),
  save: (section: string, markdown: string) =>
    request<{ note: NoteSection }>("POST", "/api/notes", { section, markdown }),
};


// -- import ----------------------------------------------------------------------------------

export interface ImportColumn { index: number; name: string; letter: string; samples: string[] }
export interface ImportField { key: string; label: string; kind: string; required: boolean; help: string; default: string }

export interface ImportLayout {
  id: string;
  entity: "claims" | "exposures";
  filename: string;
  sheets: string[];
  sheet: string;
  header_row: number;
  first_row: number;
  last_row: number;
  rows: number;
  columns: ImportColumn[];
  fields: ImportField[];
  mapping: Record<string, string | null>;
  replaces: { records: number; edits: number } | null;
}

export interface ImportProblem {
  row: number | null; field: string; label: string; column: string | null;
  message: string; severity: "error" | "warning";
}

export interface ImportCheck {
  ok: boolean;
  errors: number;
  warnings: number;
  problems: ImportProblem[];
  more: number;
  counts: { rows: number; claims?: number; exposures?: number; total?: number };
  preview: { columns: { key: string; label: string; kind: string }[]; rows: unknown[][]; file_rows: number[] } | null;
  replaces: { records: number; edits: number } | null;
}

export interface ImportRequest {
  id: string;
  sheet: string;
  header_row: number;
  mapping: Record<string, string | null>;
  dayfirst: boolean;
  decimal_comma: boolean;
}

export const importer = {
  upload: (entity: string, file: File) =>
    request<ImportLayout>("POST", `/api/import/upload?entity=${entity}&filename=${encodeURIComponent(file.name)}`, file),
  layout: (id: string, sheet: string, header_row: number | null) =>
    request<Omit<ImportLayout, "id">>("POST", "/api/import/layout", { id, sheet, header_row }),
  check: (body: ImportRequest) => request<ImportCheck>("POST", "/api/import/check", body),
  load: (body: ImportRequest) => request<{ text: string; state: Snapshot }>("POST", "/api/import/load", body),
};


// -- start from a previous project ---------------------------------------------------------

export interface PreviousProject {
  path: string;
  name: string;
  suggested_name: string;
  contract: { id: string; cedent: string; inception: string; expiration: string;
    next_inception: string; next_expiration: string } | null;
  layers: { id: number; name: string; shorthand: string }[];
  claims: number | null;
  exposures: number | null;
  settings: string[];
  notes: string[];
  versions: { id: number; label: string; final: boolean; created_at: string }[];
}

export interface FromPrevious {
  name: string;
  path: string;
  version_id: number | null;
  folder?: string;
  contract: boolean;
  settings: boolean;
  claims: boolean;
  exposures: boolean;
  notes: boolean;
  roll_forward: boolean;
}

export const previous = {
  read: (path: string) => request<PreviousProject>("GET", `/api/projects/previous?path=${encodeURIComponent(path)}`),
  create: (body: FromPrevious) => request<Snapshot>("POST", "/api/projects/from-previous", body),
};
