@echo off

if "%1"=="init" (
    uv init
    uv venv
    uv pip install pyinstaller
)

if exist ".venv\Scripts\activate.bat" (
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