"""Register the Surface Advisor in this Houdini user's pane menu."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def install():
    import hou

    plugin = Path(__file__).resolve().parent
    for asset in ("python_panels/nbflip_surface_advisor.pypanel", "panel_ui.py",
                  "panel_bridge.py", "panel_style.py", "panel_assets/flow.png",
                  "surface_advisor.py", "../dataset"):
        if not (plugin / asset).exists():
            raise FileNotFoundError(f"Missing {asset}. Keep the houdini and dataset folders together.")
    preferences = hou.getenv("HOUDINI_USER_PREF_DIR")
    if not preferences:
        raise RuntimeError("Houdini did not report its user preferences directory.")
    packages = Path(hou.text.expandString(preferences)) / "packages"
    packages.mkdir(parents=True, exist_ok=True)
    target = packages / "nbflip_surface_advisor.json"
    registration = {"hpath": plugin.as_posix()}
    if target.exists():
        if json.loads(target.read_text(encoding="utf-8-sig")) != registration:
            raise FileExistsError(f"An existing registration uses different settings. Review {target}.")
    else:
        handle = NamedTemporaryFile(mode="w", encoding="utf-8", dir=packages, suffix=".tmp", delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                json.dump(registration, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Registered Surface Advisor at {target}")
    print("Restart Houdini, then open Surface Advisor from the pane tab (+) menu.")
    return target


if __name__ == "__main__":
    install()
