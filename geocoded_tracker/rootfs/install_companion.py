"""Validate and safely install the bundled companion into the Core config mount."""

import ast
import json
import shutil
from pathlib import Path


def validate(root: Path) -> str:

    required = (
        "__init__.py",
        "config_flow.py",
        "const.py",
        "geocoder.py",
        "manifest.json",
        "repairs.py",
        "sensor.py",
        "strings.json",
        "translations/de.json",
        "translations/en.json",
        "brand/icon.png",
        "brand/logo.png",
        "brand/dark_icon.png",
        "brand/dark_logo.png",
    )

    for name in required:
        path = root / name
        if not path.is_file():
            raise SystemExit(f"Missing companion file: {path}")

    for path in root.rglob("*.py"):
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    for path in [
        root / "manifest.json",
        root / "strings.json",
        *(root / "translations").glob("*.json"),
    ]:
        json.loads(path.read_text(encoding="utf-8"))

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("domain") != "geocoded_tracker":
        raise SystemExit("Invalid companion manifest domain")
    if not manifest.get("version"):
        raise SystemExit("Companion manifest has no version")

    const_tree = ast.parse((root / "const.py").read_text(encoding="utf-8"))
    runtime_version = None
    for node in const_tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "VERSION"
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            runtime_version = node.value.value
            break

    if runtime_version != manifest["version"]:
        raise SystemExit(
            f"Companion version mismatch: manifest={manifest['version']} "
            f"runtime={runtime_version}"
        )
    return manifest["version"]


def files(root: Path) -> dict[str, bytes]:
    """Compare actual package contents, ignoring generated Python caches."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }


def install(source: Path, component_root: Path, pending: Path) -> bool:
    """Recover an interrupted swap and install only changed package contents."""
    version = validate(source)
    component_root.mkdir(parents=True, exist_ok=True)
    target = component_root / "geocoded_tracker"
    stage = component_root / ".geocoded_tracker.new"
    backup = component_root / ".geocoded_tracker.previous"
    if backup.exists() and not target.exists():
        backup.rename(target)
    if target.exists() and files(source) == files(target):
        for leftover in (stage, backup):
            if leftover.exists():
                shutil.rmtree(leftover)
        return False
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(
        source, stage, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    validate(stage)
    # Record before swapping so a process kill cannot lose the restart handshake.
    pending_tmp = pending.with_suffix(".tmp")
    pending_tmp.write_text(version, encoding="utf-8")
    pending_tmp.replace(pending)
    if backup.exists():
        shutil.rmtree(backup)
    if target.exists():
        target.rename(backup)
    try:
        stage.rename(target)
    except OSError:
        if backup.exists() and not target.exists():
            backup.rename(target)
        raise
    if backup.exists():
        shutil.rmtree(backup)
    print(f"Installed companion {version}; restart Home Assistant Core once.")
    return True


if __name__ == "__main__":
    if not Path("/homeassistant").is_dir():
        raise SystemExit("Home Assistant config mount /homeassistant is missing")
    install(
        Path("/component/geocoded_tracker"),
        Path("/homeassistant/custom_components"),
        Path("/data/companion_restart_required"),
    )
