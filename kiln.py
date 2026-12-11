import sys, os, json, subprocess as sp, shutil

PROPERTIES = {
    'version': '0.0.1'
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
        self.subcommand = None
        
        self._parse(list(args))

    def _parse(self, raw_args):
        i = 0
        end_of_options = False

        while i < len(raw_args):
            token = raw_args[i]

            if token == '--' and not end_of_options:
                end_of_options = True
                i += 1
                continue

            if not end_of_options and token.startswith('-'):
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


if __name__ == "__main__":
    if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
        os.chdir(sys.argv[1])

    args = ArgumentList(*sys.argv[2:], subcommands=['build'])

    if args.has('--help') or args.has('-h'):
        print("""Usage: kiln [options] [subcommand] [arguments]

Options:
  -h, --help     Show this help message and exit
  --version      Show version information and exit
  -S, --silent   Stay silent

Subcommands:
  build          Build the project""")
        sys.exit(0)
        
    if args.has('--version') or args.has('-v'):
        print(f"Kiln version {PROPERTIES['version']}")
        sys.exit(0)
        
    if args.subcommand == 'build':
        dont_echo = args.has('-S') or args.has('--silent')
        if args.positionals:
            os.chdir(args.positionals[0])

        print(f"Building the project...{' (silent)'if dont_echo else''}")
        with open('config.json', 'r', encoding='utf-8') as f:
            config = json.load(f)

        project_id = config.get('id')
        if project_id is None:raise ValueError('missing "id" in config.json')

        try:
            sp.run([
                "pyinstaller",
                "-D",
                "-y",
                "-w" if config.get('windowed', False) else "-c",
                "--log-level", "ERROR" if dont_echo else "INFO",
                "--clean",
                "--specpath", "build",
                "--name", project_id,
                "--contents-directory", project_id + "_data",
                "--icon", config.get('icon', 'NONE'),
                config.get('entrypoint', 'src/main.py')
            ], check=True)
        finally:
            if os.path.exists("build"):
                shutil.rmtree("build")
                if not dont_echo:print("Cleaned up temporary build files and .spec.")

    if args.subcommand == 'init':sys.exit(0)
else:
    print("Please don't import this module")
    sys.exit(0)