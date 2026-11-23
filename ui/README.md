# Freyja workbench front end (`ui/`)

The redesigned workbench: a React + TypeScript app (Vite) built into `app/static/`,
served by the desktop launcher at `/` beside its local API (`app/api/`) and the classic
Panel workbench at `/classic`. All three share one `WorkbenchState`, so the same project,
edits and results show in both workbenches.

The built bundle in `app/static/` is committed, so running or packaging the desktop app
needs no Node.js. Only changing the front end does.

## Develop

```bash
cd ui
npm install
python -m desktop --browser --port 5006   # in another terminal, from the repo root
npm run dev                               # http://localhost:5173, proxies /api, /assets, /classic to :5006
```

## Build and test

```bash
npm run build      # type-check, then build into ../app/static (with build-info.json)
npm test           # unit tests (vitest): formatting, parsing, grid patching
```

Commit `app/static/` with every change under `ui/`. `tests/test_ui_bundle.py` fails when
the bundle is older than its sources: `build-info.json` holds a sha256 of `ui/src`,
`ui/public`, `index.html`, `package.json` and `vite.config.ts` (line endings normalised),
and the test recomputes it.

## Structure

| Path | What it is |
|---|---|
| `src/lib/api.ts` | Types and calls for the local API (`app/api/server.py`). Every command sends `X-Freyja: 1` and JSON; a `Blob` body (an import file) goes as `application/octet-stream`. |
| `src/lib/store.tsx` | The latest snapshot (long-polled from `/api/state?after=rev`), preferences (theme, amounts, row density), toasts, the selected cell, the side panel's tab. |
| `src/lib/router.tsx` | A small history router; `SCREENS` lists every screen in the rail's order and `ROUTES` adds `start` and `import` (the server's `APP_ROUTES` serves the same paths). |
| `src/lib/format.ts` | en-GB formatting (tabular figures in CSS) and parsing of what users type (`250k`, `1.2m`, `01/03/2022`) and paste (Excel's tab-separated blocks). |
| `src/components/` | App shell (`TopBar`, `Rail`, `PricingSummary`, `Inspector` with Notes and History, `StatusBar`), `DataGrid`, `Field` (a form field that saves itself), `Chart` (the chart kit), `LayerTower`, `CommandPalette`, `ShortcutsDialog`, `Toasts`, `Popover`. |
| `src/screens/` | `Start` (with starting from a previous project), `Overview`, `DataScreen` (claims and exposures), `Import` (column matching and checks before loading), `Contract`, `ModelScreen` (the five models), `Changes`, `Versions`, `Compare`, `Report`. |
| `src/styles/tokens.css` | Generated design tokens. **Do not edit**: change `app/brand_tokens.py` and run `python scripts/build_tokens.py`. |
| `src/styles/base.css`, `app.css` | Global base (fonts from `/assets/fonts`) and component styles, using tokens only. |

## Rules

- **Colours only from tokens.** The semantic roles (`--fx-text`, `--fx-surface`,
  `--fx-edited`, ...) come from `app/brand_tokens.py`, where tests check every text and
  control pair against WCAG AA in light and dark.
- **Gold is never text on a light surface** (2.3:1). Gold fills carry Navy text.
- **Edits are never shown by colour alone**: the gold tint always has its corner marker.
- **Montserrat only**, self-hosted from `app/assets/fonts` (the woff2 keep `tnum`).
- **Nothing from the internet**: no CDN, no web fonts, no external URLs (tested).
- **The legal line** in `src/lib/brand.ts` is `app/theme.py`'s, word for word (tested).
- **Fields save themselves** with the grid's contract: Enter or leaving saves, Esc
  never saves, a value that cannot be read is refused under the field and nothing is
  sent. A field read from a text box keeps the same text when focused (no reformatting
  under the cursor).
- **Charts** are drawn from `app/api/charts.py` specs with `src/components/Chart.tsx`:
  `--fx-chart-1..6` in series order (never by rank), one y-axis, hairline grid, 2px
  lines, columns at most 24px with a 4px rounded end, a legend for two or more series,
  a hover readout that keyboard focus also opens, and a table view of every chart. The
  palette is validated for colour-vision separation in both themes; re-run the check
  (see `CHART_PALETTE` in `app/brand_tokens.py`) before changing it.
- **1366×768 is the smallest screen we design for.** Check new screens there with the
  side panel shut and open (`TestLaptopScreen` in `tests/test_ui_e2e.py` lists the
  routes): nothing scrolls sideways, nothing is cut. From 1280px the side panel has its
  own column; layout rules for when it is open hang off `.shell--inspector`, not
  container queries (they would trap the fixed-position tooltips).
- **The classic workbench** (`/classic`) is one link away at the foot of the rail and
  opens the same project.
