import sys, os, json, glob, urllib.request, subprocess as sp, shutil
from pathlib import Path

PROPERTIES = {
    'version': '0.1.0',
    'repo_url': 'https://raw.githubusercontent.com/Nobodyasidentity/kiln/refs/heads/main/kiln.py'
}

class Argument(str):
    def __new__(cls, value, positional=False, option=False, flag=False, subcommand=False, key=None):
        obj = super().__new__(cls, value)
        obj.info = {
            'positional': positional,
            'option': option,
            'flag': flag,
            'subcommand': subcommand,
            'key': key
        }
        return obj

class ArgumentList(list):
    def __init__(self, *args, value_options=None, subcommands=None):
        super().__init__()
        self.value_options = set(value_options or [])
        self.subcommands = set(subcommands or [])
        self.options = {}
        self.flags = set()
        self.positionals = []
        self.passthrough = []
        self.subcommand = None

        self._parse(list(args))

    def _parse(self, raw_args):
        i = 0
        while i < len(raw_args):
            token = raw_args[i]

            if token == '--':
                self.passthrough = list(raw_args[i + 1:])
                break

            if token.startswith('-'):
                if '=' in token:
                    key, val = token.split('=', 1)
                    self.options[key] = val
                    self.append(Argument(val, option=True, key=key))

                elif token in self.value_options and i + 1 < len(raw_args):
                    val = raw_args[i + 1]
                    self.options[token] = val
                    self.append(Argument(val, option=True, key=token))
                    i += 1

                elif len(token) > 2 and not token.startswith('--'):
                    for char in token[1:]:
                        flag_name = f'-{char}'
                        self.flags.add(flag_name)
                        self.append(Argument(flag_name, flag=True))

                else:
                    self.flags.add(token)
                    self.append(Argument(token, flag=True))
            else:
                if not self.subcommand and not self.positionals and token in self.subcommands:
                    self.subcommand = token
                    self.append(Argument(token, subcommand=True))
                else:
                    self.positionals.append(token)
                    self.append(Argument(token, positional=True))
            i += 1

    def has(self, arg):
        if isinstance(arg, Argument):
            return any(item == arg and item.info == arg.info for item in self)
        return arg in self.flags or arg in self.options or arg == self.subcommand or arg in self

    def get(self, arg, default=None):
        return self.options.get(arg, default)

def load_config(project_root: Path) -> dict:
    config_path = project_root / 'config.json'
    if not config_path.exists():
        raise FileNotFoundError(f"Missing config.json in {project_root}")
    with open(config_path, 'r', encoding='utf-8') as f:
        return json.load(f)

def resolve_entrypoints(config: dict, project_root: Path) -> dict[str, Path]:
    """
    Supports both modern plural 'entrypoints' dict and legacy singular 'entrypoint' string.
    Example config.json:
      "entrypoints": {
        "main": "src/main.py",
        "pre_build": "scripts/pre_build.py",
        "post_build": "scripts/post_build.py"
      }
    """
    raw = config.get('entrypoints')
    mapping: dict[str, str] = {}

    if isinstance(raw, dict):
        mapping = {str(k): str(v) for k, v in raw.items() if v}
    elif isinstance(raw, list):
        for idx, item in enumerate(raw):
            name = 'main' if idx == 0 else Path(str(item)).stem
            mapping[name] = str(item)
    elif isinstance(config.get('entrypoint'), str):
        mapping = {'main': config['entrypoint']}
    else:
        mapping = {'main': 'src/main.py'}

    resolved: dict[str, Path] = {}
    for name, rel_str in mapping.items():
        p = Path(rel_str)
        if not p.is_absolute():
            p = (project_root / p).resolve()
        resolved[name] = p
    return resolved

def run_named_entrypoint(
    name: str,
    entrypoints: dict[str, Path],
    project_root: Path,
    extra_args: list[str] | None = None,
    silent: bool = False,
    required: bool = True
) -> bool:
    target = entrypoints.get(name)
    if target is None:

        candidate = Path(name)
        if not candidate.is_absolute():
            candidate = (project_root / candidate).resolve()
        if candidate.is_file():
            target = candidate
        elif required:
            available = ', '.join(entrypoints.keys()) or 'none'
            raise KeyError(f"Unknown entrypoint '{name}'. Defined entrypoints: {available}")
        else:
            return False

    if not target.is_file():
        raise FileNotFoundError(f"Entrypoint '{name}' target not found: {target}")

    if not silent:
        print(f"Running entrypoint '{name}' ({target.relative_to(project_root) if target.is_relative_to(project_root) else target})...")

    cmd = [sys.executable, str(target), *(extra_args or [])]
    sp.run(cmd, cwd=str(project_root), check=True)
    return True

def _expand_include_entries(entries, project_root: Path, flag_name: str, seen_pairs: set) -> list[str]:
    """Expands wildcard/recursive globs while preserving nested directory structure for PyInstaller."""
    flags = []
    for entry in entries:
        if isinstance(entry, str):
            raw_src = entry
            explicit_dest = None
        elif isinstance(entry, dict) and 'src' in entry:
            raw_src = entry['src']
            explicit_dest = entry.get('dest')
        else:
            continue

        norm_src = raw_src.replace('\\', '/')
        parts = norm_src.split('/')
        anchor_parts = []
        for part in parts:
            if any(ch in part for ch in ('*', '?', '[')):
                break
            anchor_parts.append(part)

        anchor_rel = Path(*anchor_parts) if anchor_parts else Path('.')
        anchor_abs = (project_root / anchor_rel).resolve()

        pattern_abs = str(project_root / Path(norm_src))
        matches = glob.glob(pattern_abs, recursive=True)

        if not matches:
            src_path = Path(raw_src)
            if not src_path.is_absolute():
                src_path = (project_root / src_path).resolve()
            dest = explicit_dest if explicit_dest is not None else (
                anchor_rel.as_posix() if anchor_parts else '.'
            )
            pair = (str(src_path), dest)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                flags.extend([flag_name, f"{src_path}{os.pathsep}{dest}"])
            continue

        for match_str in sorted(matches):
            match_path = Path(match_str).resolve()
            if match_path.is_dir():
                continue

            if explicit_dest is not None:
                dest = explicit_dest
            else:
                try:
                    rel_to_anchor = match_path.parent.relative_to(anchor_abs)
                    dest_path = anchor_rel / rel_to_anchor
                    dest = dest_path.as_posix() if dest_path.as_posix() != '.' else '.'
                except ValueError:
                    dest = anchor_rel.as_posix() if anchor_parts else '.'

            pair = (str(match_path), dest)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                flags.extend([flag_name, f"{match_path}{os.pathsep}{dest}"])

    return flags

def resolve_include_flags(config: dict, project_root: Path) -> list[str]:
    """Converts config['include'] entries (including ** recursive globs) into PyInstaller CLI flags."""
    include = config.get('include', {})
    if not isinstance(include, dict):
        return []

    flags = []
    seen_data = set()
    seen_bins = set()

    flags.extend(_expand_include_entries(include.get('data', []), project_root, '--add-data', seen_data))
    flags.extend(_expand_include_entries(include.get('binaries', []), project_root, '--add-binary', seen_bins))

    for mod in include.get('hidden_imports', []):
        if isinstance(mod, str) and mod.strip():
            flags.extend(['--hidden-import', mod.strip()])

    return flags

def cmd_build(args: ArgumentList, project_root: Path, silent: bool):
    config = load_config(project_root)
    project_id = config.get('id')
    if project_id is None:
        raise ValueError('missing "id" in config.json')

    entrypoints = resolve_entrypoints(config, project_root)
    skip_hooks = args.has('--no-hooks')

    target_ep_name = args.get('--entrypoint') or args.get('-e') or 'main'
    if target_ep_name not in entrypoints:
        available = ', '.join(entrypoints.keys())
        raise KeyError(f"Build target entrypoint '{target_ep_name}' not found. Available: {available}")

    build_target = entrypoints[target_ep_name]
    out_name = project_id if target_ep_name == 'main' else f"{project_id}_{target_ep_name}"

    print(f"Building '{out_name}'...{' (silent)' if silent else ''}")

    if not skip_hooks and 'pre_build' in entrypoints:
        run_named_entrypoint('pre_build', entrypoints, project_root, silent=silent, required=False)

    icon = config.get('icon', 'NONE')
    if icon != 'NONE' and not Path(icon).is_absolute():
        icon = str((project_root / icon).resolve())

    include_flags = resolve_include_flags(config, project_root)

    cmd = [
        "pyinstaller",
        "-D",
        "-y",
        "-w" if config.get('windowed', False) else "-c",
        "--log-level", "ERROR" if silent else "INFO",
        "--clean",
        "--specpath", str(project_root / "build"),
        "--name", out_name,
        "--contents-directory", out_name + "_data",
        "--icon", icon,
        *include_flags,
        str(build_target)
    ]

    try:
        sp.run(cmd, cwd=str(project_root), check=True)
    finally:
        build_dir = project_root / "build"
        if build_dir.exists():
            shutil.rmtree(build_dir)
            if not silent:
                print("Cleaned up temporary build files and .spec.")

    if not skip_hooks and 'post_build' in entrypoints:
        run_named_entrypoint('post_build', entrypoints, project_root, silent=silent, required=False)

def cmd_run(args: ArgumentList, project_root: Path, silent: bool):
    config = load_config(project_root)
    entrypoints = resolve_entrypoints(config, project_root)

    ep_name = args.positionals[0] if args.positionals else 'main'
    extra_args = args.passthrough if args.passthrough else args.positionals[1:]
    run_named_entrypoint(ep_name, entrypoints, project_root, extra_args=extra_args, silent=silent, required=True)

def cmd_clean(args: ArgumentList, project_root: Path, silent: bool):
    removed = []
    for folder_name in ('build', 'dist'):
        target = project_root / folder_name
        if target.exists():
            shutil.rmtree(target)
            removed.append(folder_name)

    for spec_file in project_root.glob('*.spec'):
        spec_file.unlink()
        removed.append(spec_file.name)

    if args.has('--all') or args.has('-a'):
        for cache_dir in project_root.rglob('__pycache__'):
            if '.venv' not in cache_dir.parts:
                shutil.rmtree(cache_dir)
                removed.append(str(cache_dir.relative_to(project_root)))

    if not silent:
        if removed:
            print(f"Cleaned: {', '.join(removed)}")
        else:
            print("Workspace is already clean.")

def cmd_upgrade(args: ArgumentList, silent: bool):
    self_path = Path(__file__).resolve()
    url = args.get('--url') or PROPERTIES['repo_url']

    if not silent:
        print(f"Fetching latest kiln.py from {url}...")

    req = urllib.request.Request(url, headers={'User-Agent': f"Kiln/{PROPERTIES['version']}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        new_code = resp.read().decode('utf-8')

    if 'PROPERTIES' not in new_code or 'ArgumentList' not in new_code:
        raise RuntimeError("Downloaded file failed sanity check; aborting upgrade.")

    self_path.write_text(new_code, encoding='utf-8', newline='\n')
    if not silent:
        print(f"Successfully upgraded {self_path}")

if __name__ == "__main__":
    if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
        os.chdir(sys.argv[1])

    args = ArgumentList(
        *sys.argv[2:],
        value_options=['-e', '--entrypoint', '--url'],
        subcommands=['build', 'run', 'clean', 'upgrade', 'init']
    )

    if args.has('--help') or args.has('-h') or not args.subcommand:
        print("""Usage: kiln [options] <subcommand> [arguments]

Options:
  -h, --help              Show this help message and exit
  -v, --version           Show version information and exit
  -S, --silent            Stay silent

Subcommands:
  build [-e <name>]       Build an entrypoint (default: 'main') + run pre/post_build hooks
  run [name] [-- args]    Run a named entrypoint in .venv (default: 'main')
  clean [-a, --all]       Remove build/, dist/, and .spec files (-a also clears __pycache__)
  upgrade                 Update kiln.py in-place from GitHub
  init                    Initialize a new Kiln project""")
        sys.exit(0)

    if args.has('--version') or args.has('-v'):
        print(f"Kiln version {PROPERTIES['version']}")
        sys.exit(0)

    dont_echo = args.has('-S') or args.has('--silent')
    project_root = Path.cwd().resolve()

    if args.subcommand == 'build':
        cmd_build(args, project_root, dont_echo)
    elif args.subcommand == 'run':
        cmd_run(args, project_root, dont_echo)
    elif args.subcommand == 'clean':
        cmd_clean(args, project_root, dont_echo)
    elif args.subcommand == 'upgrade':
        cmd_upgrade(args, dont_echo)
    elif args.subcommand == 'init':
        sys.exit(0)
else:
    print("Please don't import this module")
    sys.exit(0)