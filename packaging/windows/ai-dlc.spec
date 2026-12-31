from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

root = Path(SPECPATH).resolve().parents[1]
datas = [
    (str(root / ".env.example"), "."),
    (str(root / "config"), "config"),
    (str(root / "stacks"), "stacks"),
    (str(root / ".github" / "agents"), ".github/agents"),
    (str(root / "app" / "v2" / "templates"), "app/v2/templates"),
    (str(root / "frontend" / "dist" / "ai-dlc-console" / "browser"), "frontend/browser"),
]
for distribution in ("langgraph", "langchain-core", "github-copilot-sdk", "keyring"):
    datas += copy_metadata(distribution)

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("uvicorn")
    + collect_submodules("keyring.backends")
    + ["psycopg", "psycopg_binary"]
)

a = Analysis(
    [str(root / "scripts" / "windows_launcher.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="AI-DLC", console=True)
coll = COLLECT(exe, a.binaries, a.datas, name="AI-DLC")
