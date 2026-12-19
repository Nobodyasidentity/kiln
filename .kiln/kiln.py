#!/usr/bin/env python3
"""Kiln - a small build tool for Python apps. Run `python kiln.py init my-app` to start."""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import venv
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if sys.version_info < (3, 8):
    sys.exit("kiln: Python 3.8 or newer is required")

KILN_VERSION = "0.1.0"
PYINSTALLER_REQ = "pyinstaller>=6.0"  # >=6 is needed for --contents-directory

IS_WIN = os.name == "nt"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == ".kiln" else HERE
KILN_DIR = ROOT / ".kiln"
SRC = ROOT / "src"
BUILD = ROOT / "build"
CONFIG = ROOT / "config.json"
VENV_DIR = KILN_DIR / "venv"
WORK_DIR = KILN_DIR / "work"
STATE_FILE = VENV_DIR / "kiln-state.json"
VENV_PY = VENV_DIR / ("Scripts/python.exe" if IS_WIN else "bin/python")

KNOWN_KEYS = {
    "name", "id", "version", "python", "entrypoints", "icon", "gui", "dependencies", "dev_dependencies",
    "data", "binaries", "hidden_imports", "hooks", "tasks", "build", "build_args",
}
BUILTINS = ("init", "build", "run", "test", "tasks", "size", "publish", "add", "remove", "sync", "clean", "info")
BACKENDS = ("pyinstaller", "nuitka", "zipapp", "wheel")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
HOOK_NAMES = ("pre_build", "post_build")
SILENT = False


class KilnError(Exception):
    pass


def say(message: str) -> None:
    if not SILENT:
        print(f"> {message}", flush=True)


def rel(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def run(cmd: List[Any], cwd: Optional[Path] = None) -> int:
    try:
        return subprocess.call([str(c) for c in cmd], cwd=str(cwd) if cwd else None)
    except OSError as exc:
        raise KilnError(f"could not start {cmd[0]}: {exc}")


def rmtree(path: Path) -> None:
    if not path.exists():
        return

    def retry(func, p, _err):
        os.chmod(p, stat.S_IWRITE)
        func(p)

    kwargs = {"onexc": retry} if sys.version_info >= (3, 12) else {"onerror": retry}
    shutil.rmtree(path, **kwargs)


def write_text(path: Path, content: str, crlf: bool = False, only_new: bool = True) -> bool:
    if only_new and path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\r\n" if crlf else "\n") as fh:
        fh.write(content)
    return True


def derive_id(text: str) -> str:
    return re.sub(r"[^a-z0-9_-]", "", text.lower()).lstrip("-_")


def normalize_id(text: str) -> str:
    app_id = re.sub(r"\s+", "", text).lower()
    if not ID_RE.match(app_id):
        raise KilnError(
            f'config.json: id "{text}" is not usable. After lowercasing and removing '
            "spaces it may only contain a-z, 0-9, '-' and '_' (and must start with a letter or digit)."
        )
    return app_id


def load_raw() -> Dict[str, Any]:
    if not CONFIG.exists():
        raise KilnError(
            f"no config.json found in {ROOT}\n"
            "  Create a project here with:  kiln init"
        )
    try:
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise KilnError(f"config.json is not valid JSON: {exc}")
    if not isinstance(raw, dict):
        raise KilnError("config.json must contain a JSON object")
    return raw


def _string_list(raw: Dict[str, Any], key: str) -> List[str]:
    value = raw.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise KilnError(f'config.json: "{key}" must be a list of strings')
    return [v.strip() for v in value if v.strip()]


def _include_list(raw: Dict[str, Any], key: str) -> List[Any]:
    value = raw.get(key) or []
    if not isinstance(value, list):
        raise KilnError(f'config.json: "{key}" must be a list')
    out: List[Any] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict) and isinstance(item.get("src"), str) and item["src"].strip():
            dest = item.get("dest")
            if dest is not None and not isinstance(dest, str):
                raise KilnError(f'config.json: "dest" in "{key}" must be a string')
            out.append({"src": item["src"].strip(), "dest": dest})
        else:
            raise KilnError(f'config.json: every "{key}" entry must be a path string or {{"src": ..., "dest": ...}}')
    return out


def _tasks(raw: Dict[str, Any]) -> Dict[str, List[str]]:
    value = raw.get("tasks") or {}
    if not isinstance(value, dict):
        raise KilnError('config.json: "tasks" must be an object mapping task names to commands')
    out: Dict[str, List[str]] = {}
    for name, steps in value.items():
        if isinstance(steps, str):
            steps = [steps]
        if not (isinstance(steps, list) and steps and all(isinstance(x, str) and x.strip() for x in steps)):
            raise KilnError(f'config.json: task "{name}" must be a command string or a list of command strings')
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
            raise KilnError(f'config.json: task name "{name}" may only contain letters, digits, - and _')
        if name in BUILTINS:
            raise KilnError(f'config.json: task "{name}" clashes with the built-in "{name}" command')
        out[name] = [x.strip() for x in steps]
    return out


def normalize(raw: Dict[str, Any]) -> Dict[str, Any]:
    for key in raw:
        if key not in KNOWN_KEYS and not key.startswith(("_", "$", "//")):
            print(f"kiln: warning: unknown key \"{key}\" in config.json (ignored)", file=sys.stderr)

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise KilnError('config.json: "name" is required (the display name of your app)')
    name = name.strip()

    explicit_id = raw.get("id")
    if isinstance(explicit_id, str) and explicit_id.strip():
        app_id = normalize_id(explicit_id)
    else:
        app_id = derive_id(name)
        if not ID_RE.match(app_id):
            raise KilnError('config.json: could not derive an "id" from the name; please set "id" yourself')

    version = raw.get("version", "0.1.0")
    if not isinstance(version, str) or not version.strip():
        raise KilnError('config.json: "version" must be a string such as "1.0.0"')

    build = raw.get("build", "pyinstaller")
    if build not in BACKENDS:
        raise KilnError(f'config.json: "build" must be one of: {", ".join(BACKENDS)}')

    eps = raw.get("entrypoints")
    if eps is None and build == "wheel":
        eps = {}
    if not isinstance(eps, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and v.strip() for k, v in eps.items()
    ):
        raise KilnError('config.json: "entrypoints" must map names to script paths relative to the project folder, e.g. {"main": "src/main.py"}')
    if build != "wheel" and "main" not in eps:
        raise KilnError('config.json: "entrypoints" needs a "main" entry')
    eps = {k: v.strip() for k, v in eps.items()}

    hooks_raw = raw.get("hooks") or {}
    if not isinstance(hooks_raw, dict) or not all(
        k in HOOK_NAMES and isinstance(v, str) for k, v in hooks_raw.items()
    ):
        raise KilnError('config.json: "hooks" may contain "pre_build" and/or "post_build", each a script path relative to the project root')
    hooks = {k: v.strip() for k, v in hooks_raw.items() if v.strip()}

    python = raw.get("python")
    if python is not None and not (isinstance(python, str) and re.fullmatch(r"(pypy)?\d+\.\d+(\.\d+)?", python.strip())):
        raise KilnError('config.json: "python" must be a version such as "3.12", "3.12.4" or "pypy3.10"')

    icon = raw.get("icon") or None
    if icon is not None and not isinstance(icon, str):
        raise KilnError('config.json: "icon" must be a path relative to the project root')

    gui = raw.get("gui", False)
    if not isinstance(gui, bool):
        raise KilnError('config.json: "gui" must be true or false')

    return {
        "name": name,
        "id": app_id,
        "version": version.strip(),
        "python": python.strip() if python else None,
        "build": build,
        "entrypoints": eps,
        "hooks": hooks,
        "icon": icon,
        "gui": gui,
        "dependencies": _string_list(raw, "dependencies"),
        "dev_dependencies": _string_list(raw, "dev_dependencies"),
        "tasks": _tasks(raw),
        "data": _include_list(raw, "data"),
        "binaries": _include_list(raw, "binaries"),
        "hidden_imports": _string_list(raw, "hidden_imports"),
        "build_args": _string_list(raw, "build_args"),
    }


def load_config() -> Dict[str, Any]:
    return normalize(load_raw())


def write_raw(raw: Dict[str, Any]) -> None:
    write_text(CONFIG, json.dumps(raw, indent=2, ensure_ascii=False) + "\n", only_new=False)


def include_pairs(entries: List[Any], key: str) -> List[Tuple[Path, str]]:
    pairs: List[Tuple[Path, str]] = []
    root = ROOT.resolve()
    for entry in entries:
        raw_src = entry if isinstance(entry, str) else entry["src"]
        dest_override = None if isinstance(entry, str) else entry.get("dest")
        pattern = raw_src.replace("\\", "/")
        if any(c in pattern for c in "*?["):
            matches = [Path(m) for m in sorted(glob.glob(str(ROOT / pattern), recursive=True))]
        else:
            matches = [ROOT / pattern] if (ROOT / pattern).exists() else []
        folders = [m.resolve() for m in matches if m.is_dir()]
        matches = [m for m in matches if not any(f in m.resolve().parents for f in folders)]
        if not matches:
            raise KilnError(f'"{key}" entry "{raw_src}" matched nothing')
        for match in matches:
            resolved = match.resolve()
            try:
                relative = resolved.relative_to(root)
            except ValueError:
                raise KilnError(f'"{key}" entry "{raw_src}" must be inside the project folder')
            if dest_override is not None:
                dest = dest_override
            elif resolved.is_dir():
                dest = relative.as_posix()
            else:
                dest = relative.parent.as_posix()
            if (match, dest) not in pairs:
                pairs.append((match, dest))
    return pairs


def expand_includes(entries: List[Any], key: str, flag: str) -> List[Any]:
    flags: List[Any] = []
    for src, dest in include_pairs(entries, key):
        flags += [flag, f"{src}{os.pathsep}{dest}"]
    return flags


def check_project(cfg: Dict[str, Any], for_build: bool, entry_name: Optional[str] = "main") -> None:
    if not SRC.is_dir():
        raise KilnError(f"missing source folder: {rel(SRC)}/")
    if entry_name is not None:
        if entry_name not in cfg["entrypoints"]:
            raise KilnError(f'unknown entrypoint "{entry_name}". Defined: {", ".join(cfg["entrypoints"])}')
        entry = ROOT / cfg["entrypoints"][entry_name]
        if not entry.is_file():
            raise KilnError(f'entrypoint "{entry_name}" not found: {rel(entry)}')
    if not for_build:
        return
    if cfg["icon"] and not (ROOT / cfg["icon"]).is_file():
        raise KilnError(f'icon not found: {cfg["icon"]}  (path is relative to the project root)')
    expand_includes(cfg["data"], "data", "--add-data")
    expand_includes(cfg["binaries"], "binaries", "--add-binary")
    for hook in cfg["hooks"].values():
        if not (ROOT / hook).is_file():
            raise KilnError(f"hook script not found: {hook}  (paths are relative to the project root)")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def req_name(spec: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    return canonical(match.group(1)) if match else spec.strip().lower()


def tool_requirements(cfg: Dict[str, Any]) -> List[str]:
    build = cfg["build"]
    if build == "nuitka":
        return ["nuitka"] + (["patchelf"] if sys.platform.startswith("linux") else [])
    if build == "wheel":
        return ["build"]
    if build == "zipapp":
        return []
    reqs = [PYINSTALLER_REQ]
    icon = cfg["icon"]
    if icon and Path(icon).suffix.lower() not in (".ico", ".icns"):
        reqs.append("pillow")
    return reqs


LOCAL_UV = KILN_DIR / "uv" / ("uv.exe" if IS_WIN else "uv")
UV = shutil.which("uv") or (str(LOCAL_UV) if LOCAL_UV.exists() else None)


def download_uv() -> str:
    import hashlib
    import platform
    import tarfile
    import tempfile
    import urllib.request
    import zipfile

    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(platform.machine().lower())
    if not arch:
        raise KilnError(f"no uv download for CPU type {platform.machine()}; install uv from https://docs.astral.sh/uv/ and retry")
    if IS_WIN:
        triple, ext = f"{arch}-pc-windows-msvc", "zip"
    elif sys.platform == "darwin":
        triple, ext = f"{arch}-apple-darwin", "tar.gz"
    else:
        triple, ext = f"{arch}-unknown-linux-gnu", "tar.gz"
    url = f"https://github.com/astral-sh/uv/releases/latest/download/uv-{triple}.{ext}"

    say("Downloading uv (needed to provide the pinned Python)")
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read()
        with urllib.request.urlopen(url + ".sha256", timeout=60) as resp:
            expected = resp.read().decode().split()[0].lower()
    except OSError as exc:
        raise KilnError(f"could not download uv: {exc}\n  Install uv from https://docs.astral.sh/uv/ and retry")
    if hashlib.sha256(data).hexdigest() != expected:
        raise KilnError("the downloaded uv failed its checksum, so it was discarded")

    name = LOCAL_UV.name
    with tempfile.TemporaryFile() as tmp:
        tmp.write(data)
        tmp.seek(0)
        if ext == "zip":
            with zipfile.ZipFile(tmp) as archive:
                member = next((n for n in archive.namelist() if n.split("/")[-1] == name), None)
                payload = archive.read(member) if member else None
        else:
            with tarfile.open(fileobj=tmp, mode="r:gz") as archive:
                member = next((m for m in archive.getmembers() if m.isfile() and m.name.split("/")[-1] == name), None)
                payload = archive.extractfile(member).read() if member else None
    if payload is None:
        raise KilnError("the downloaded uv archive did not contain uv")
    LOCAL_UV.parent.mkdir(parents=True, exist_ok=True)
    LOCAL_UV.write_bytes(payload)
    os.chmod(LOCAL_UV, 0o755)
    return str(LOCAL_UV)


def venv_healthy() -> bool:
    if not VENV_PY.exists():
        return False
    try:
        subprocess.run([str(VENV_PY), "-c", "pass" if UV else "import pip"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        return False
    return True


def pip_install(reqs: List[str], target: Optional[Path] = None) -> int:
    extra = ["--target", target] if target else []
    if UV:
        return run([UV, "pip", "install", "--quiet", "--python", VENV_PY, *extra, *reqs])
    return run([VENV_PY, "-m", "pip", "install", "--disable-pip-version-check", "--quiet", *extra, *reqs])


def read_state() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def create_venv(python: Optional[str]) -> None:
    say("Creating virtual environment (.kiln/venv)" + (f" with Python {python}" if python else ""))
    rmtree(VENV_DIR)
    if UV:
        if run([UV, "venv", "--quiet", "--python", python or sys.executable, VENV_DIR]) == 0:
            return
        if python:
            raise KilnError(f"uv could not set up Python {python} (see the output above)")
    try:
        venv.EnvBuilder(with_pip=True).create(str(VENV_DIR))
    except Exception as exc:
        raise KilnError(
            f"could not create the virtual environment: {exc}\n"
            "  On Debian/Ubuntu you may need:  sudo apt install python3-venv"
        )


def sync(cfg: Dict[str, Any], force: bool = False) -> None:
    global UV
    python = cfg["python"]
    if python and not UV:
        UV = download_uv()
    tools, deps, dev = tool_requirements(cfg), cfg["dependencies"], cfg["dev_dependencies"]
    want = {"tools": tools, "deps": deps, "dev": dev, "python": python}
    state = read_state()
    healthy = venv_healthy()

    if healthy and state and not force and all(state.get(k) == v for k, v in want.items()):
        return

    rebuild = force or not healthy or state is None or state.get("python") != python
    if not rebuild:
        before = {req_name(d) for d in state.get("deps", []) + state.get("dev", [])}
        rebuild = bool(before - {req_name(d) for d in deps + dev})
    if rebuild:
        create_venv(python)

    wanted = [*tools, *deps, *dev]
    if wanted:
        say("Installing dependencies" if deps or dev else "Installing build tools")
        if pip_install(wanted) != 0:
            raise KilnError("pip could not install the requested packages (see the output above)")
    STATE_FILE.write_text(json.dumps(want), encoding="utf-8")


def version_tuple(version: str):
    nums = [min(int(n), 65535) for n in re.findall(r"\d+", version)[:4]]
    return tuple(nums + [0] * (4 - len(nums)))


def write_version_file(cfg: Dict[str, Any], path: Path) -> None:
    vt = version_tuple(cfg["version"])
    strings = [
        ("CompanyName", ""),
        ("FileDescription", cfg["name"]),
        ("FileVersion", cfg["version"]),
        ("InternalName", cfg["id"]),
        ("OriginalFilename", cfg["id"] + ".exe"),
        ("ProductName", cfg["name"]),
        ("ProductVersion", cfg["version"]),
    ]
    body = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in strings)
    text = (
        "# UTF-8\n"
        "VSVersionInfo(\n"
        f"  ffi=FixedFileInfo(filevers={vt}, prodvers={vt}, mask=0x3f, flags=0x0, "
        "OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        f"    StringFileInfo([StringTable('040904B0', [{body}])]),\n"
        "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
        "  ]\n"
        ")\n"
    )
    write_text(path, text, only_new=False)


def run_hook(cfg: Dict[str, Any], hook: str, app_id: str, out_dir: Path) -> None:
    script = cfg["hooks"].get(hook)
    if not script:
        return
    say(f"Running {hook} hook: {script}")
    env = dict(os.environ, KILN_APP_NAME=cfg["name"], KILN_APP_ID=app_id,
               KILN_APP_VERSION=cfg["version"], KILN_OUTPUT_DIR=str(out_dir),
               KILN_PROJECT_DIR=str(ROOT))
    try:
        code = subprocess.call([str(VENV_PY), str(ROOT / script)], cwd=str(ROOT), env=env)
    except OSError as exc:
        raise KilnError(f"could not run hook {script}: {exc}")
    if code != 0:
        raise KilnError(f"{hook} hook failed (exit code {code})")


def run_tool(cmd: List[Any], tool: str, env: Optional[Dict[str, str]] = None) -> None:
    command = [str(c) for c in cmd]
    if SILENT:
        try:
            result = subprocess.run(command, cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, universal_newlines=True, errors="replace")
        except OSError as exc:
            raise KilnError(f"could not start {tool}: {exc}")
        if result.returncode != 0:
            print(result.stdout, file=sys.stderr)
            raise KilnError(f"{tool} failed")
        return
    try:
        code = subprocess.call(command, cwd=str(ROOT), env=env)
    except OSError as exc:
        raise KilnError(f"could not start {tool}: {exc}")
    if code != 0:
        raise KilnError(f"{tool} failed (see the output above)")


def build_pyinstaller(cfg: Dict[str, Any], entry_name: str, app_id: str, out_dir: Path) -> Optional[str]:
    cmd: List[Any] = [
        VENV_PY, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--log-level", "ERROR" if SILENT else "WARN",
        "--onedir",
        "--name", app_id,
        "--contents-directory", f"{app_id}_data",
        "--distpath", BUILD,
        "--workpath", WORK_DIR,
        "--specpath", WORK_DIR,
        "--paths", SRC,
        "--add-data", f"{CONFIG}{os.pathsep}.",
    ]
    if cfg["gui"]:
        cmd.append("--windowed")
    if cfg["icon"] or not sys.platform.startswith("linux"):
        cmd += ["--icon", ROOT / cfg["icon"] if cfg["icon"] else "NONE"]
    if IS_WIN:
        version_file = WORK_DIR / "version_info.txt"
        write_version_file(cfg, version_file)
        cmd += ["--version-file", version_file]
    cmd += expand_includes(cfg["data"], "data", "--add-data")
    cmd += expand_includes(cfg["binaries"], "binaries", "--add-binary")
    for module in cfg["hidden_imports"]:
        cmd += ["--hidden-import", module]
    cmd += cfg["build_args"]
    cmd.append(ROOT / cfg["entrypoints"][entry_name])
    run_tool(cmd, "PyInstaller")
    exe = out_dir / (app_id + (".exe" if IS_WIN else ""))
    return rel(exe) if exe.exists() else None


def build_nuitka(cfg: Dict[str, Any], entry_name: str, app_id: str, out_dir: Path) -> Optional[str]:
    entry = ROOT / cfg["entrypoints"][entry_name]
    cmd: List[Any] = [VENV_PY, "-m", "nuitka", "--standalone", "--remove-output",
                      f"--output-dir={WORK_DIR}", f"--include-data-files={CONFIG}=config.json"]
    if SILENT:
        cmd.append("--quiet")
    if SILENT or not sys.stdin.isatty():
        cmd.append("--assume-yes-for-downloads")
    if IS_WIN:
        numeric = ".".join(str(n) for n in version_tuple(cfg["version"]))
        cmd += [f"--product-name={cfg['name']}", f"--product-version={numeric}",
                f"--file-version={numeric}", f"--file-description={cfg['name']}"]
        if cfg["gui"]:
            cmd.append("--windows-console-mode=disable")
        if cfg["icon"] and Path(cfg["icon"]).suffix.lower() == ".ico":
            cmd.append(f"--windows-icon-from-ico={ROOT / cfg['icon']}")
    for src, dest in include_pairs(cfg["data"], "data") + include_pairs(cfg["binaries"], "binaries"):
        if src.is_dir():
            cmd.append(f"--include-data-dir={src}={dest}")
        else:
            cmd.append(f"--include-data-files={src}={dest}/{src.name}" if dest != "." else f"--include-data-files={src}={src.name}")
    for module in cfg["hidden_imports"]:
        cmd.append(f"--include-module={module}")
    cmd += cfg["build_args"]
    cmd.append(entry)

    run_tool(cmd, "Nuitka", env=venv_env())
    dist = WORK_DIR / f"{entry.stem}.dist"
    if not dist.is_dir():
        raise KilnError(f"Nuitka finished but {rel(dist)}/ was not created")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(dist), str(out_dir))
    for produced in (f"{entry.stem}.bin", f"{entry.stem}.exe"):
        if (out_dir / produced).exists():
            final = out_dir / (app_id + (".exe" if IS_WIN else ""))
            (out_dir / produced).rename(final)
            return rel(final)
    return None


def build_zipapp(cfg: Dict[str, Any], entry_name: str, app_id: str, out_dir: Path) -> Optional[str]:
    import zipapp

    stage = WORK_DIR / "zipapp"
    stage.mkdir(parents=True)
    if cfg["dependencies"] and pip_install(cfg["dependencies"], target=stage) != 0:
        raise KilnError("could not install the dependencies into the archive (see the output above)")
    for path in SRC.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            target = stage / path.relative_to(SRC)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    shutil.copy2(ROOT / cfg["entrypoints"][entry_name], stage / "__main__.py")
    if any(stage.rglob("*.so")) or any(stage.rglob("*.pyd")):
        print("kiln: warning: a dependency has compiled modules, which cannot be loaded from inside a .pyz", file=sys.stderr)

    out_dir.mkdir(parents=True)
    archive = out_dir / f"{app_id}.pyz"
    zipapp.create_archive(stage, archive, interpreter="/usr/bin/env python3", compressed=True)
    shutil.copy2(CONFIG, out_dir / "config.json")
    for src, dest in include_pairs(cfg["data"], "data"):
        place = out_dir / dest
        if src.is_dir():
            shutil.copytree(src, place, dirs_exist_ok=True)
        else:
            place.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, place / src.name)
    return f"python {rel(archive)}"


def build_wheel(cfg: Dict[str, Any], entry_name: Optional[str], app_id: str, out_dir: Path) -> Optional[str]:
    packages = [p for p in SRC.iterdir() if p.is_dir() and (p / "__init__.py").is_file()]
    modules = [p.stem for p in SRC.glob("*.py")]
    if not packages and not modules:
        raise KilnError(f'a wheel needs a package in src/, for example src/{app_id.replace("-", "_")}/__init__.py')

    stage = WORK_DIR / "wheel"
    shutil.copytree(SRC, stage / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    lines = [
        "[build-system]",
        'requires = ["setuptools>=68"]',
        'build-backend = "setuptools.build_meta"',
        "",
        "[project]",
        f"name = {json.dumps(app_id)}",
        f"version = {json.dumps(cfg['version'])}",
        f"description = {json.dumps(cfg['name'])}",
        f"dependencies = {json.dumps(cfg['dependencies'])}",
    ]
    if cfg["python"] and not cfg["python"].startswith("pypy"):
        lines.append(f"requires-python = {json.dumps('>=' + cfg['python'])}")
    if (ROOT / "README.md").is_file():
        shutil.copy2(ROOT / "README.md", stage / "README.md")
        lines.append('readme = "README.md"')
    lines += ["", "[tool.setuptools]", f"py-modules = {json.dumps(modules)}",
              "", "[tool.setuptools.packages.find]", 'where = ["src"]']
    (stage / "pyproject.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    out_dir.mkdir(parents=True)
    run_tool([VENV_PY, "-m", "build", "--outdir", out_dir, *cfg["build_args"], stage], "build")
    return None


BACKEND_FUNCS = {"pyinstaller": build_pyinstaller, "nuitka": build_nuitka, "zipapp": build_zipapp, "wheel": build_wheel}


def cmd_build(args) -> None:
    started = time.perf_counter()
    cfg = load_config()
    backend = cfg["build"]
    entry_name = None if backend == "wheel" else args.entrypoint
    check_project(cfg, for_build=True, entry_name=entry_name)
    if (cfg["python"] or "").startswith("pypy") and backend in ("pyinstaller", "nuitka"):
        raise KilnError(f'{backend} cannot build with {cfg["python"]}. Use CPython for builds, or set "build" to "zipapp" or "wheel".')
    sync(cfg)

    app_id = cfg["id"] if entry_name in (None, "main") else f'{cfg["id"]}_{entry_name}'
    out_dir = BUILD / app_id
    if not args.no_hooks:
        run_hook(cfg, "pre_build", app_id, out_dir)
    rmtree(out_dir)
    rmtree(WORK_DIR)
    WORK_DIR.mkdir(parents=True)

    say(f'Building {cfg["name"]} {cfg["version"]} ({backend})')
    hint = BACKEND_FUNCS[backend](cfg, entry_name, app_id, out_dir)
    if not out_dir.is_dir():
        raise KilnError(f"the build finished but {rel(out_dir)}/ was not created")

    if not args.no_hooks:
        run_hook(cfg, "post_build", app_id, out_dir)

    if not SILENT:
        print()
        print(f"  Output: {rel(out_dir)}/")
        if backend == "wheel":
            print(f"  Files:  {', '.join(sorted(p.name for p in out_dir.iterdir()))}")
        elif hint:
            print(f"  Run it: {hint}")
        print(f"\nBUILD SUCCESSFUL in {time.perf_counter() - started:.1f}s")


def cmd_publish(args) -> None:
    cfg = load_config()
    if cfg["build"] != "wheel":
        raise KilnError('publish is for libraries: set "build": "wheel" in config.json first')
    out = BUILD / cfg["id"]
    files = sorted(p for p in out.iterdir() if p.suffix == ".whl" or p.name.endswith(".tar.gz")) if out.is_dir() else []
    if not files:
        raise KilnError(f"nothing to publish in {rel(out)}/. Build it first with: kiln build")
    sync(cfg)
    if subprocess.run([str(VENV_PY), "-c", "import twine"], capture_output=True).returncode != 0:
        say("Installing twine")
        if pip_install(["twine"]) != 0:
            raise KilnError("could not install twine (see the output above)")
    env = venv_env()
    if run_with_env([VENV_PY, "-m", "twine", "check", *files], env) != 0:
        raise KilnError("twine rejected the package metadata (see the output above)")
    target = "TestPyPI" if args.test else "PyPI"
    if not args.yes:
        if not sys.stdin.isatty():
            raise KilnError("refusing to upload without a confirmation. Add --yes to skip the question.")
        if input(f"Upload {', '.join(p.name for p in files)} to {target}? [y/N] ").strip().lower() not in ("y", "yes"):
            raise KilnError("cancelled, nothing was uploaded")
    cmd = [VENV_PY, "-m", "twine", "upload", *(["--repository", "testpypi"] if args.test else []), *files]
    if run_with_env(cmd, env) != 0:
        raise KilnError("the upload failed (see the output above)")


def cmd_run(extra: List[str]) -> int:
    cfg = load_config()
    if not cfg["entrypoints"]:
        raise KilnError('this project has no entrypoints (it is a library). Use `kiln test` or a task instead')
    name = "main"
    if extra and extra[0] in cfg["entrypoints"]:
        name, extra = extra[0], extra[1:]
    if extra and extra[0] == "--":
        extra = extra[1:]
    check_project(cfg, for_build=False, entry_name=name)
    sync(cfg)
    return run([VENV_PY, ROOT / cfg["entrypoints"][name], *extra], cwd=ROOT)


def venv_env() -> Dict[str, str]:
    env = dict(os.environ, VIRTUAL_ENV=str(VENV_DIR))
    env["PATH"] = str(VENV_PY.parent) + os.pathsep + env.get("PATH", "")
    env.pop("PYTHONHOME", None)
    return env


def cmd_test(extra: List[str]) -> int:
    cfg = load_config()
    sync(cfg)
    if subprocess.run([str(VENV_PY), "-c", "import pytest"], capture_output=True).returncode != 0:
        say("Installing pytest")
        if pip_install(["pytest"]) != 0:
            raise KilnError("could not install pytest (see the output above)")
    env = venv_env()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    return run_with_env([VENV_PY, "-m", "pytest", *extra], env)


def run_with_env(cmd: List[Any], env: Dict[str, str], shell: bool = False) -> int:
    try:
        return subprocess.call(cmd if shell else [str(c) for c in cmd], cwd=str(ROOT), env=env, shell=shell)
    except OSError as exc:
        raise KilnError(f"could not start {cmd[0] if not shell else cmd}: {exc}")


def run_task(cfg: Dict[str, Any], name: str, stack: tuple = ()) -> int:
    if name in stack:
        raise KilnError("tasks depend on each other in a loop: " + " -> ".join((*stack, name)))
    sync(cfg)
    env = venv_env()
    env.update(KILN_APP_NAME=cfg["name"], KILN_APP_ID=cfg["id"], KILN_APP_VERSION=cfg["version"], KILN_PROJECT_DIR=str(ROOT))
    for step in cfg["tasks"][name]:
        if step.startswith("@"):
            target = step[1:]
            code = run_task(cfg, target, (*stack, name)) if target in cfg["tasks"] else main([target])
        else:
            say(f"{name}: {step}")
            code = run_with_env(step, env, shell=True)
        if code != 0:
            raise KilnError(f'task "{name}" stopped at "{step}" (exit code {code})')
    return 0


def cmd_tasks(_args) -> None:
    tasks = load_config()["tasks"]
    if not tasks:
        print('No tasks yet. Add some under "tasks" in config.json, e.g. {"lint": "ruff check src"}')
    for name, steps in tasks.items():
        print(f"{name:<14}{' && '.join(steps)}")


def cmd_shell() -> int:
    cfg = load_config()
    sync(cfg)
    say("Entering the project environment. Type 'exit' to leave.")
    env = venv_env()
    if IS_WIN:
        env["PROMPT"] = "(kiln) " + env.get("PROMPT", "$P$G")
        shell = [env.get("COMSPEC", "cmd.exe"), "/k"]
    else:
        shell = [env.get("SHELL", "/bin/sh")]
    try:
        return subprocess.call(shell, cwd=str(ROOT), env=env)
    except OSError as exc:
        raise KilnError(f"could not start a shell: {exc}")


def cmd_add(args) -> None:
    raw = load_raw()
    key = "dev_dependencies" if args.dev else "dependencies"
    deps = list(raw.get(key) or [])
    for spec in args.packages:
        spec = spec.strip()
        for i, existing in enumerate(deps):
            if req_name(existing) == req_name(spec):
                deps[i] = spec
                break
        else:
            deps.append(spec)
    updated = dict(raw, **{key: deps})
    sync(normalize(updated))
    write_raw(updated)
    say("Added: " + ", ".join(args.packages))


def cmd_remove(args) -> None:
    updated = dict(load_raw())
    for wanted in args.packages:
        for key in ("dependencies", "dev_dependencies"):
            current = list(updated.get(key) or [])
            keep = [d for d in current if req_name(d) != req_name(wanted)]
            if len(keep) != len(current):
                updated[key] = keep
                break
        else:
            raise KilnError(f'"{wanted}" is not listed in config.json dependencies or dev_dependencies')
    sync(normalize(updated))
    write_raw(updated)
    say("Removed: " + ", ".join(args.packages))


def cmd_sync(args) -> None:
    sync(load_config(), force=args.force)
    say("Environment is up to date")


def cmd_clean(args) -> None:
    rmtree(BUILD)
    rmtree(WORK_DIR)
    if args.all:
        rmtree(VENV_DIR)
        for cache in SRC.rglob("__pycache__"):
            rmtree(cache)
    say("Cleaned build output" + (", virtual environment and caches" if args.all else ""))


def human_size(count: int) -> str:
    size = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def cmd_size(args) -> None:
    cfg = load_config()
    name = cfg["id"] if args.entrypoint == "main" else f'{cfg["id"]}_{args.entrypoint}'
    out = BUILD / name
    if not out.is_dir():
        raise KilnError(f"{rel(out)}/ does not exist yet. Build it first with: kiln build")
    depth = max(1, args.depth)
    sizes: Dict[str, int] = {}
    folders = set()
    files = 0
    for path in out.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        parts = path.relative_to(out).parts
        if parts[0] == f"{name}_data":
            parts = parts[1:]
        key = "/".join(parts[:depth])
        if len(parts) > depth:
            folders.add(key)
        sizes[key] = sizes.get(key, 0) + path.stat().st_size
        files += 1
    total = sum(sizes.values())
    ranked = sorted(sizes.items(), key=lambda item: item[1], reverse=True)
    shown, rest = ranked[: args.top], ranked[args.top:]
    width = max((len(k) + (k in folders) for k, _ in shown), default=0)

    print(f"{cfg['name']} {cfg['version']}  {rel(out)}/  {human_size(total)} in {files} files\n")
    for key, size in shown:
        share = size / total if total else 0
        label = key + ("/" if key in folders else "")
        print(f"  {label:<{width}}  {human_size(size):>9}  {share:>4.0%}  {'█' * round(share * 24)}")
    if rest:
        leftover = sum(size for _, size in rest)
        print(f"  {f'... {len(rest)} more':<{width}}  {human_size(leftover):>9}  {leftover / total:>4.0%}")
    print(f"\nThe program file also holds your compiled code and pure-Python libraries, so it can't be split up here.")
    if folders and depth == 1:
        print("Look inside folders with:  kiln size -d 2")


def cmd_info(_args) -> None:
    cfg = load_config()
    entry = ROOT / cfg["entrypoints"].get("main", "-")
    print(f"Name        {cfg['name']}")
    print(f"ID          {cfg['id']}")
    print(f"Version     {cfg['version']}")
    print(f"Entrypoint  {rel(entry)}{'' if entry.is_file() else '  (missing!)'}")
    others = [k for k in cfg["entrypoints"] if k != "main"]
    if others:
        print(f"Also        {', '.join(others)}  (run <name>, build -e <name>)")
    if cfg["hooks"]:
        print(f"Hooks       {', '.join(f'{k}: {v}' for k, v in cfg['hooks'].items())}")
    print(f"Icon        {cfg['icon'] or '-'}")
    print(f"Window      {'GUI (no console)' if cfg['gui'] else 'console'}")
    print(f"Build       {cfg['build']}")
    print(f"Output      build/{cfg['id']}/" + (f"  (support files in {cfg['id']}_data/)" if cfg["build"] == "pyinstaller" else ""))
    print(f"Python      {cfg['python'] or 'whichever runs Kiln'}")
    print(f"Packages    {', '.join(cfg['dependencies']) or '-'}")
    if cfg["dev_dependencies"]:
        print(f"Dev         {', '.join(cfg['dev_dependencies'])}")
    if cfg["tasks"]:
        print(f"Tasks       {', '.join(cfg['tasks'])}")
    print(f"Venv        {'ready' if venv_healthy() else 'not created yet'}  (.kiln/venv)")
    print(f"Kiln        {KILN_VERSION} on Python {sys.version.split()[0]}{' (using uv)' if UV else ''}")


WRAPPER_BAT = r'''@echo off
setlocal
set "KILN_PY=%~dp0.kiln\kiln.py"

where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if not errorlevel 1 goto use_python

echo kiln: Python 3 was not found. Install it from https://www.python.org/downloads/ 1>&2
exit /b 1

:use_py
py -3 "%KILN_PY%" %*
exit /b %ERRORLEVEL%

:use_python
python "%KILN_PY%" %*
exit /b %ERRORLEVEL%
'''

WRAPPER_SH = r'''#!/bin/sh
DIR="$(cd "$(dirname "$0")" && pwd)"
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1; then
    exec "$py" "$DIR/.kiln/kiln.py" "$@"
  fi
done
echo "kiln: Python 3 was not found. Install it from https://www.python.org/downloads/" >&2
exit 1
'''

GITIGNORE = '''.kiln/venv/
.kiln/work/
.kiln/uv/
build/
__pycache__/
*.py[cod]
'''

MAIN_PY = r'''import json
import sys
from pathlib import Path


def app_dir() -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    here = Path(__file__).resolve().parent
    if here.is_file():
        return here.parent
    return here if "__compiled__" in globals() else here.parent


def main() -> None:
    config = json.loads((app_dir() / "config.json").read_text(encoding="utf-8"))
    print(f"Hello from {config['name']} v{config['version']}!")


if __name__ == "__main__":
    main()
'''

README = r'''# @NAME@
Run `kiln build` (Windows) or `./kiln build` (macOS/Linux) to get the app in `build/@ID@/`; settings live in `config.json`.
'''


def pretty_name(folder: str) -> str:
    words = re.split(r"[-_\s]+", folder.strip())
    return " ".join(w[:1].upper() + w[1:] for w in words if w) or "My App"


def create_project(target: Path, name_arg: Optional[str], library: bool = False) -> tuple:
    if target.exists() and not target.is_dir():
        raise KilnError(f"{target} exists and is not a folder")
    if (target / "config.json").exists():
        raise KilnError(f"{target} already contains a config.json")

    name = (name_arg or pretty_name(target.name)).strip()
    app_id = derive_id(name)
    if not ID_RE.match(app_id):
        raise KilnError('could not make an app id from that name; pass --name "Something with letters"')

    def fill(template: str) -> str:
        return template.replace("@NAME@", name).replace("@ID@", app_id)

    if library:
        package = app_id.replace("-", "_")
        if not package.isidentifier():
            raise KilnError(f'"{app_id}" cannot be used as a Python package name; pick a name that starts with a letter')
        config = {"name": name, "id": app_id, "version": "0.1.0", "build": "wheel", "dependencies": []}
    else:
        config = {
            "name": name,
            "id": app_id,
            "version": "0.1.0",
            "entrypoints": {"main": "src/main.py"},
            "icon": "",
            "gui": False,
            "dependencies": [],
            "data": [],
        }
    target.mkdir(parents=True, exist_ok=True)
    write_text(target / "config.json", json.dumps(config, indent=2) + "\n")
    if library:
        write_text(target / "src" / package / "__init__.py", f'__version__ = "0.1.0"\n')
    else:
        write_text(target / "src" / "main.py", fill(MAIN_PY))
    write_text(target / "kiln.bat", WRAPPER_BAT, crlf=True)
    write_text(target / "kiln", WRAPPER_SH)
    try:
        os.chmod(target / "kiln", 0o755)
    except OSError:
        pass
    write_text(target / ".gitignore", GITIGNORE)
    write_text(target / "README.md", fill(README))

    tool = target / ".kiln" / "kiln.py"
    if not tool.exists() or tool.resolve() != Path(__file__).resolve():
        tool.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(__file__, tool)
    return name, app_id


def offer_init() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    try:
        print(f"There is no config.json in {ROOT}.")
        if input("Create a new Kiln project here? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            raise KilnError("no project here. Run `kiln init` when you want to create one.")
        default = pretty_name(ROOT.name)
        name = input(f"App name [{default}]: ").strip() or default
    except EOFError:
        return
    name, app_id = create_project(ROOT, name)
    print(f'Created "{name}" (id: {app_id}) in {ROOT}\n')


def cmd_init(args) -> None:
    name, app_id = create_project(Path(args.directory or ".").resolve(), args.name, args.library)
    where = f"'{args.directory}'" if args.directory else "the current folder"
    print(f'Created "{name}" (id: {app_id}) in {where}\n')
    print("Next:")
    if args.directory:
        d = args.directory
        print(f'  cd "{d}"' if " " in d else f"  cd {d}")
    print("  kiln build       (Windows)")
    print("  ./kiln build     (macOS / Linux)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kiln",
        description="Kiln - build Python apps with one command.",
        epilog=(
            "run [entrypoint] [-- args]   everything after 'run' goes to your app\n"
            "<task>                       run a task from \"tasks\" in config.json (see: tasks)\n"
            "(no command)                 open a shell with the project's virtual environment active\n"
            "\n"
            "-S / --silent goes before the command:  kiln -S build"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"kiln {KILN_VERSION}")
    parser.add_argument("-S", "--silent", action="store_true", help="only print errors and program output")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    p = sub.add_parser("init", help="create a new project")
    p.add_argument("directory", nargs="?", help="folder to create (default: current folder)")
    p.add_argument("--name", help="app display name (default: taken from the folder name)")
    p.add_argument("--library", action="store_true", help="create a library that builds a wheel instead of an app")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("build", help="build the app into build/<id>/")
    p.add_argument("-e", "--entrypoint", default="main", metavar="NAME",
                   help='entrypoint to build (default: "main"); output goes to build/<id>_<name>/')
    p.add_argument("--no-hooks", action="store_true", help="skip pre_build/post_build hooks")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("add", help="add dependencies and install them")
    p.add_argument("packages", nargs="+", metavar="package")
    p.add_argument("--dev", action="store_true", help="add to dev_dependencies (installed, never needed by the app)")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("remove", help="remove dependencies")
    p.add_argument("packages", nargs="+", metavar="package")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("sync", help="make the virtual environment match config.json")
    p.add_argument("--force", action="store_true", help="recreate the environment from scratch")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("clean", help="delete build output")
    p.add_argument("--all", action="store_true", help="also delete the virtual environment")
    p.set_defaults(func=cmd_clean)

    sub.add_parser("run", help="run the app from source (kiln run [entrypoint] [-- args])")
    sub.add_parser("test", help="run the tests with pytest (kiln test [pytest args])")
    sub.add_parser("info", help="show the resolved project settings").set_defaults(func=cmd_info)
    sub.add_parser("tasks", help="list the tasks defined in config.json").set_defaults(func=cmd_tasks)

    p = sub.add_parser("publish", help="upload the built wheel and sdist to PyPI (build is \"wheel\")")
    p.add_argument("--test", action="store_true", help="upload to TestPyPI instead")
    p.add_argument("-y", "--yes", action="store_true", help="skip the confirmation question")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("size", help="show what takes up space in the build")
    p.add_argument("-d", "--depth", type=int, default=1, help="folder levels to group by (default: 1)")
    p.add_argument("-n", "--top", type=int, default=15, help="how many rows to show (default: 15)")
    p.add_argument("-e", "--entrypoint", default="main", metavar="NAME", help='which build to inspect (default: "main")')
    p.set_defaults(func=cmd_size)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    global SILENT
    while argv and argv[0] in ("-S", "--silent"):
        SILENT = True
        argv.pop(0)

    started = time.perf_counter()
    command = argv[0] if argv else ""
    try:
        if command in ("", *BUILTINS) and command != "init" and not CONFIG.exists():
            offer_init()
        if not argv:
            return cmd_shell()
        if command == "run":
            return cmd_run(argv[1:])
        if command == "test":
            return cmd_test(argv[1:])
        if command and not command.startswith("-") and command not in BUILTINS:
            try:
                cfg = load_config()
            except KilnError:
                cfg = None
            if cfg and command in cfg["tasks"]:
                return run_task(cfg, command)
        parser = build_parser()
        args = parser.parse_args(argv)
        if not getattr(args, "func", None):
            parser.print_help()
            return 0
        command = args.command
        args.func(args)
    except KilnError as exc:
        print(f"\nkiln: {exc}", file=sys.stderr)
        if command == "build" and not SILENT:
            print(f"\nBUILD FAILED in {time.perf_counter() - started:.1f}s", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nkiln: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
