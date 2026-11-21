# Freyja desktop app

The Treaty Pricing Workbench as a desktop application: a window (pywebview) showing the
Panel workbench, which runs inside the same process on `127.0.0.1`. Everything the window
loads (Bokeh, Panel, Tabulator, hvPlot charts, fonts) is served by that local server, so
the app works with no network connection at all.

## Run from source

```bash
pip install -e ".[panel,excel,curve-fitting,desktop]"
python -m desktop                              # window; falls back to the web browser
python -m desktop --project "C:\Users\me\Documents\Freyja Projects\Acme XoL 2027.freyja"
python -m desktop --browser --port 8765        # default browser, fixed port
# or: hatch run desktop:run -- --project <path>
```

| Option | Meaning |
|---|---|
| `--project PATH` | Open this project (a `<name>.freyja` folder; the suffix may be left out). Refused if another Freyja window on this computer has it open, or if its `project.lock` names another computer (the message says which, who and since when). Without it the most recently used project opens, as in the browser workbench. |
| `--force` | With `--project`: open it even though its `project.lock` names another computer (Freyja cannot check that computer; the lock is taken over and changes from two computers at once can conflict). Never overrides another window on this computer. |
| `--browser` | Use the default web browser instead of a window. |
| `--port N` | Serve on `127.0.0.1:N` (default: a free port). Only this computer can connect. |
| `--classic` | Open the classic (Panel) workbench only. Without it the window shows the new workbench, which links to the classic one at `/classic` for the screens it has not rebuilt yet; both share the same project. |

Closing the window stops the server, closes the project (its `project.lock` is
removed) and stops the background simulation process. When no window can be opened — pywebview not installed, no GUI toolkit, or no
display — the workbench opens in the default browser instead and stops when its last tab
has been closed for about half a minute (or on Ctrl+C in the console).

## Build the Windows app

On the Windows machine, with Python 3.10+ and Rust (<https://rustup.rs>) installed, from
the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File desktop\build_windows.ps1
```

Or just double-click `desktop\build_and_install.cmd`: it runs the script with `-Install -SkipTests` and logs the steps to `dist\build-log.txt`.

Add `-Install` to also install it for your Windows user (no administrator rights needed):
the app goes to `%LOCALAPPDATA%\Programs\Freyja` (or `-InstallDir <folder>`), a **Freyja**
shortcut with the Freyja icon goes on the Desktop and in the Start menu — double-click it to
start the app — and Freyja is registered in **Settings > Apps** with its uninstaller. Close
Freyja before reinstalling. To install an app you have already built, without building again,
double-click `desktop\install.cmd` (it runs `desktop\install_windows.ps1`).

## Uninstall

Any of these removes the app folder, the Desktop and Start-menu shortcuts and the Settings >
Apps entry, after asking first:

- **Settings > Apps > Installed apps > Freyja Pricing Workbench > Uninstall** (or right-click
  Freyja in the Start menu > Uninstall);
- double-click **`Uninstall Freyja.cmd`** in `%LOCALAPPDATA%\Programs\Freyja`;
- double-click `desktop\uninstall.cmd` in the repository.

Your projects are never removed, nor is the legacy database. Freyja's own settings in
`%USERPROFILE%\.freyja` (recent projects, window storage, logs) are kept unless you run
`desktop\uninstall_windows.ps1 -RemoveSettings`. `-DryRun` lists what would be removed and
removes nothing; `-Yes` skips the questions (and closes a running Freyja).

The script creates `.venv-desktop`, builds the pyre wheel with `maturin build --release`,
installs it with the `panel`, `excel`, `curve-fitting` and `desktop` extras, runs the test
suite against the installed wheel (`-SkipTests` skips it) and runs PyInstaller with
`desktop\freyja.spec`. The app is the folder `dist\Freyja\`: start `Freyja.exe`, or copy
or zip the whole folder to another machine (it needs no Python there). Put it somewhere
you can write to, e.g. `%LOCALAPPDATA%\Programs\Freyja`.

The window uses the Microsoft Edge WebView2 Runtime, which Windows 10 and 11 normally
already have; without it (or if the window cannot open for another reason) the app opens
in the default browser instead.

`desktop/freyja.spec` is a one-folder build. Besides the code it bundles `app/assets/`
(brand CSS, fonts), `examples/panel_demo/` (Load demo data), Bokeh's and Panel's static
JS/CSS (through the PyInstaller contrib hooks for bokeh and panel) and the Rust extension
`pyre._core`. It refuses to start if `pyre._core` cannot be imported.

## Where things live

| What | Where |
|---|---|
| Projects (the source of truth) | `Documents\Freyja Projects\<name>.freyja\` by default (`FREYJA_PROJECTS_DIR` overrides); any folder you choose works. See [Project file format](../docs/project_format.md). |
| Recent projects list | `%USERPROFILE%\.freyja\recent.json` (`FREYJA_HOME` overrides the folder) |
| Window storage (e.g. the dark-mode choice) | `%USERPROFILE%\.freyja\webview\` |
| Log of the packaged app | `%USERPROFILE%\.freyja\logs\desktop.log` |
| Legacy database (used only when no project is open) | packaged app: `%USERPROFILE%\.freyja\workbench.db`; from source: `data\workbench.db` (`FREYJA_LEGACY_DB` overrides both) |

Nothing is written inside the app folder, so replacing `dist\Freyja\` with a newer build
keeps every project and setting.
