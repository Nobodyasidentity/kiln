# Kiln

Kiln builds Python apps with one command. It creates and manages the virtual environment, installs your dependencies, and packages the result, all driven by a single `config.json`.

```
kiln build
```

Kiln is one file (`kiln.py`) and uses only the Python standard library.

## Quick start

Kiln needs Python 3.8 or newer to run. Put `kiln.py` (and `kiln.bat` on Windows) in an empty folder, then:

```
python kiln.py init my-app
cd my-app
kiln build            (Windows)
./kiln build          (macOS / Linux)
```

`init` creates the project below. If you run a command in a terminal in a folder without a `config.json`, Kiln offers to create a project there instead of failing.

```
config.json     all settings
src/main.py     your code
kiln.bat        Windows wrapper (commit it)
kiln            macOS/Linux wrapper (commit it)
.kiln/kiln.py   the tool itself (commit it)
.kiln/venv/     the virtual environment (generated, git-ignored)
.kiln/work/     temporary build files (generated, git-ignored)
build/<id>/     the finished app (generated, git-ignored)
```

The wrappers run `.kiln/kiln.py` with whichever Python 3 is installed, so the project builds the same way on any machine. Use `kiln` on Windows and `./kiln` on macOS/Linux; the examples below write `kiln`.

`kiln init --library` creates a library project instead, and `kiln init --name "My App"` sets the display name.

## Commands

| Command | What it does |
| --- | --- |
| `kiln` | Opens a shell with the project's virtual environment active |
| `kiln build [-e name] [--no-hooks]` | Builds the app into `build/<id>/`. `-e` builds another entrypoint into `build/<id>_name/` |
| `kiln run [name] [-- args]` | Runs an entrypoint from source (default `main`). If the first word is not an entrypoint name, everything is passed to your app |
| `kiln test [pytest args]` | Runs pytest in the environment (installed on first use). `src/` is on the import path |
| `kiln add [--dev] pkg...` | Adds to `dependencies` (or `dev_dependencies`) in `config.json` and installs. The file is only changed if the install works |
| `kiln remove pkg...` | Removes from either list. The environment is rebuilt so nothing lingers |
| `kiln <task>` | Runs a task from `config.json` |
| `kiln tasks` | Lists your tasks |
| `kiln size [-d depth] [-n rows] [-e name]` | Shows what takes up space in a finished build, largest first. `-d 2` looks inside folders |
| `kiln publish [--test] [-y]` | Uploads a `"wheel"` build to PyPI, or to TestPyPI with `--test`. Always asks first unless `-y` |
| `kiln sync [--force]` | Makes the environment match `config.json` (`--force` recreates it) |
| `kiln clean [--all]` | Deletes build output. `--all` also deletes the environment and `__pycache__` folders |
| `kiln info` | Shows the settings Kiln resolved from `config.json` |
| `kiln init [folder] [--name ...] [--library]` | Creates a new project |

Put `-S` before a command to silence Kiln's own output: `kiln -S build`. Build tool output is then shown only if the build fails.

Quote version specifiers so your shell does not treat `>` as a redirect: `kiln add "requests>=2.31"`.

## config.json

Paths are relative to the project folder. `name` is always required; apps also need `entrypoints`. Unknown keys produce a warning. Keys starting with `_`, `$` or `//` are ignored, so you can use them for notes.

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Display name |
| `id` | from `name` | Executable and folder name. Always lowercased with spaces removed; letters, digits, `-` and `_` only |
| `version` | `"0.1.0"` | Shown in file properties on Windows and readable at runtime |
| `build` | `"pyinstaller"` | How to package: `pyinstaller`, `nuitka`, `zipapp` or `wheel` (see [Build types](#build-types)) |
| `python` | the Python running Kiln | `"3.12"`, `"3.12.4"` or `"pypy3.10"`. Kiln fetches it with uv (see [Python versions](#python-versions)) |
| `entrypoints` | required for apps | Named scripts, for example `{"main": "src/main.py", "tool": "src/tool.py"}`. `main` is the app. Not needed for `"wheel"` |
| `icon` | none | `.ico` on Windows, `.icns` on macOS. PyInstaller also accepts `.png`. Nuitka uses `.ico` on Windows only. With no icon, PyInstaller is told not to add one |
| `gui` | `false` | `true` hides the console window (PyInstaller; Nuitka on Windows) |
| `dependencies` | `[]` | pip requirements the app needs, such as `"requests>=2"` |
| `dev_dependencies` | `[]` | Installed in the environment for development (linters, test tools) but not part of the app |
| `data` | `[]` | Files, folders or globs to bundle, such as `"data/*"` or `"assets/**/*.png"`. See [Bundled files](#bundled-files) |
| `binaries` | `[]` | Same as `data`, for extra DLLs or shared libraries |
| `hidden_imports` | `[]` | Modules the build cannot find by itself (`pyinstaller`, `nuitka`) |
| `hooks` | none | Scripts to run around a build (see [Hooks and tasks](#hooks-and-tasks)) |
| `tasks` | none | Your own commands (see [Hooks and tasks](#hooks-and-tasks)) |
| `build_args` | `[]` | Extra arguments passed straight to the build tool |

Example:

```json
{
  "name": "My App",
  "version": "1.0.0",
  "python": "3.13",
  "entrypoints": { "main": "src/main.py" },
  "icon": "assets/icon.ico",
  "dependencies": ["requests>=2"],
  "dev_dependencies": ["ruff"],
  "data": ["data/*"],
  "tasks": { "lint": "ruff check src", "ship": ["@test", "@build"] }
}
```

## Build types

Set `"build"` to choose how the project is packaged. The same `config.json` keys apply to all of them where they make sense.

| `build` | Result | Notes |
| --- | --- | --- |
| `pyinstaller` | A folder app in `build/<id>/` | Runs as one-dir with `<id>_data/` instead of `_internal/` holding the support files. Needs `pyinstaller>=6`, which Kiln installs. Builds for the OS it runs on |
| `nuitka` | A compiled native app in `build/<id>/` | Compiles your code to C, so the program is faster and harder to reverse, but builds take longer. Needs a C compiler. Nuitka asks to download one on Windows; in silent or non-interactive runs Kiln lets it download without asking |
| `zipapp` | `build/<id>/<id>.pyz` | One small file. The target machine needs Python. Dependencies are included, but compiled modules cannot load from inside a zip (Kiln warns). `config.json` and `data` files are placed next to the `.pyz` |
| `wheel` | A wheel and an sdist in `build/<id>/` | For libraries. Kiln writes the `pyproject.toml` itself from `config.json` and includes `README.md` if there is one. Your code goes in `src/<package>/__init__.py` (or single modules in `src/`). App-only keys such as `icon`, `data` and `entrypoints` are ignored. Publish with `kiln publish` |

`kiln init --library` creates a project already set up for `"wheel"`.

A first Nuitka build can take a minute or more, even for a tiny app. Sizes depend heavily on your dependencies; `kiln size` shows where the space goes.

## Python versions

`python` pins the interpreter used for the project's environment. When it is set, Kiln uses [uv](https://docs.astral.sh/uv/) to create the environment, which downloads that Python if needed.

- If `uv` is not installed, Kiln downloads it into `.kiln/uv/` and verifies the download against the published SHA-256 checksum.
- Changing `python` rebuilds the environment.
- If uv is on your `PATH`, Kiln also uses it for faster environments and installs even when `python` is not set. Without it, Kiln uses `venv` and `pip`.
- `pypy3.10`-style values work for `run`, `test`, tasks, and for `zipapp` and `wheel` builds. PyInstaller and Nuitka do not support PyPy, so Kiln stops with a clear message if you try to build an app with them.

Kiln itself still needs some Python 3.8+ installed to run `kiln.py`; `python` only controls the project's environment.

## Bundled files

`data` and `binaries` entries can be:

- a file or folder: `"data/logo.png"`, `"data"`
- a glob: `"data/*"`, `"assets/**/*.png"` (`**` searches subfolders)
- an object with a destination: `{"src": "data/logo.png", "dest": "images"}`

Files keep their path relative to the project folder inside the app (`data/logo.png` is found at `data/logo.png`). A glob that matches a folder bundles that folder with everything in it, so `"data/*"` on its own covers nested folders. An entry that matches nothing is an error.

Apps also bundle `config.json`. The template `src/main.py` includes this helper, which finds `config.json` and your data files whether you run from source, from a PyInstaller or Nuitka build, or from a `.pyz`:

```python
def app_dir() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    here = Path(__file__).resolve().parent
    if here.is_file():
        return here.parent
    return here if "__compiled__" in globals() else here.parent
```

Then read files with `app_dir() / "data" / "logo.png"`.

## Hooks and tasks

**Hooks** are Python scripts that run in the project's environment before and after a build. A failing hook stops the build. Skip them with `kiln build --no-hooks`.

```json
"hooks": { "pre_build": "scripts/pre.py", "post_build": "scripts/post.py" }
```

They get these environment variables: `KILN_APP_NAME`, `KILN_APP_ID`, `KILN_APP_VERSION`, `KILN_OUTPUT_DIR` and `KILN_PROJECT_DIR`.

**Tasks** are your own commands, run with `kiln <name>`. A task is one command or a list of commands run in order, with the environment's tools on `PATH`. The first failing step stops the task. A step starting with `@` runs another task or Kiln command first, like a dependency.

```json
"tasks": {
  "lint": "ruff check src",
  "ship": ["@test", "@build", "echo built $KILN_APP_VERSION"]
}
```

Tasks get the same variables as hooks except `KILN_OUTPUT_DIR`. Task names may only use letters, digits, `-` and `_`, and cannot be the name of a built-in command. Tasks that loop back to each other are reported as an error.

## Notes

- Dependencies listed in `config.json` are the source of truth. Removing one rebuilds the environment so stale packages do not stay behind. There is no lockfile.
- `kiln publish` uses twine. Set `TWINE_USERNAME=__token__` and `TWINE_PASSWORD` to your API token, or let twine prompt for them.
- PyInstaller, Nuitka and zipapp builds are for the operating system you run them on. Build on Windows to get a Windows app.
- Commit `kiln.bat`, `kiln` and `.kiln/kiln.py` so anyone can build the project. On Windows, mark the macOS/Linux wrapper executable for git: `git update-index --chmod=+x kiln`.