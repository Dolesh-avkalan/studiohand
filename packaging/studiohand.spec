# PyInstaller: three programs that share one folder. Build with scripts/build_exe.py.
import os
from PyInstaller.utils.hooks import collect_submodules, collect_dynamic_libs
root = os.path.abspath(os.path.join(SPECPATH, ".."))
p = lambda *a: os.path.join(root, *a)
datas = [(p("app", "ui"), "app/ui"), (p("addon", "studiohand_addon.py"), "addon"), (p("addon", "studiohand_start.py"), "addon"),
         (p("comfy_addon"), "comfy_addon"), (p("freecad_addon"), "freecad_addon"), (p("omniverse_addon"), "omniverse_addon"), (p("jobs"), "jobs"), (p("features"), "features"), (p("templates"), "templates"),
         (p("workflows"), "workflows"), (p("AGENTS.md"), "."), (p("docs"), "docs"),
         *[(p("cloudflare", f), os.path.join("cloudflare", os.path.dirname(f))) for f in (
             "relay_server_cf.js", "wrangler.toml", "public/kit.zip", "tools/package.json", "tools/package-lock.json")], (p("LICENSE"), ".")]
paths = [root, p("gateway"), p("client")]
skip = ["numpy", "tkinter", "unittest", "pytest", "IPython"]
app = Analysis([p("app", "main.py")], pathex=paths, datas=datas, excludes=skip,
               hiddenimports=["llm_worker", "worker_tools", "worker_web", "worker_image", "worker_cad", "worker_policy", "comfy_adapter", "omniverse_adapter", "freecad_bridge", "kicad_adapter", "websocket"] + collect_submodules("kipy"),
               binaries=collect_dynamic_libs("pynng"))
cli = Analysis([p("client", "client.py")], pathex=paths, excludes=skip + ["webview"], hiddenimports=["relay_crypto"])
icon, version = p("packaging", "studiohand.ico"), os.environ.get("STUDIOHAND_VERSION_FILE")
app_exe = EXE(PYZ(app.pure), app.scripts, exclude_binaries=True, name="Studiohand", console=False, upx=False,
              icon=icon, version=version)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, exclude_binaries=True, name="studiohand-cli", console=True, upx=False,
              icon=icon, version=version)
# the same command line without a console: what Codex and others start as a connected tool opens no terminal
mcp_exe = EXE(PYZ(cli.pure), cli.scripts, exclude_binaries=True, name="studiohand-mcp", console=False, upx=False,
              icon=icon, version=version)
COLLECT(app_exe, app.binaries, app.datas, cli_exe, mcp_exe, cli.binaries, cli.datas, name="Studiohand", upx=False)

