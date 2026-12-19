@echo off

if "%1"=="init" (
    uv venv
    uv pip install pyinstaller
    (
        echo:{
        echo:  "id": "kilnproject",
        echo:  "entrypoints": {
        echo:    "main": "src/main.py"
        echo:  }
        echo:}
    )  > config.json
    if not exist "src\" mkdir src\
    echo #!/usr/bin/env python > src\main.py
)

if exist ".venv\Scripts\activate.bat" (
    echo Activating virtual enviornment
    call .venv\Scripts\activate.bat
)

if not exist ".venv\kiln.py" (
    echo Downloading kiln.py...
    curl -fsSL "https://raw.githubusercontent.com/Nobodyasidentity/kiln/refs/heads/main/kiln.py" -o ".venv\kiln.py"
)

if "%1"=="" (
    cmd /k
) else (
    uv run python .venv\kiln.py "%~dp0." %*
)