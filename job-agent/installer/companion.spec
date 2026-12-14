# Build two entry points with one private Python runtime and Playwright driver.
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, copy_metadata

here = Path(SPECPATH)
src = here.parent
icon = str(here / "jobagent.ico")
data = [(icon, "."), (str(src / "COMPANION.md"), ".")]
data += collect_data_files("playwright", includes=["driver/**"], excludes=["**/.local-browsers/**"])
data += collect_data_files("playwright_stealth") + copy_metadata("playwright-stealth")
a = Analysis([str(src / "desktop_app.py"), str(src / "frontend_runner.py")],
             pathex=[str(src)], datas=data, hiddenimports=["socks"])
pyz = PYZ(a.pure)

def executable(name, script, console):
    entries = [item for item in a.scripts if item[0] not in ("desktop_app", "frontend_runner") or item[0] == script]
    assert entries[-1][0] == script
    return EXE(pyz, entries, [], name=name, icon=icon, exclude_binaries=True,
               console=console, upx=False)

app = executable("JobAgent", "desktop_app", False)
worker = executable("JobAgentWorker", "frontend_runner", True)
bundle = COLLECT(app, worker, a.binaries, a.datas, name="JobAgent", upx=False)
