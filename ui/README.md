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
| `src/lib/api.ts` | Types and calls for the local API (`app/api/server.py`). Every command sends `X-Freyja: 1` and JSON. |
| `src/lib/store.tsx` | The latest snapshot (long-polled from `/api/state?after=rev`), preferences (theme, amounts, row density), toasts, the selected cell. |
| `src/lib/router.tsx` | A small history router: `/start`, `/overview`, `/claims`, `/exposures`, `/changes`. |
| `src/lib/format.ts` | en-GB formatting (tabular figures in CSS) and parsing of what users type (`250k`, `1.2m`, `01/03/2022`). |
| `src/components/` | App shell (`TopBar`, `Rail`, `PricingSummary`, `Inspector`, `StatusBar`), `DataGrid`, `LayerTower`, `CommandPalette`, `ShortcutsDialog`, `Toasts`, `Popover`. |
| `src/screens/` | `Start`, `Overview`, `DataScreen` (claims and exposures), `Changes`. |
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
- Screens not rebuilt yet link to `/classic`, which opens the same project.
