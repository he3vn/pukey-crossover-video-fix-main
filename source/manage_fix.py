#!/usr/bin/env python3
"""Beginner-friendly installer, status checker, and uninstaller for the
PUKEY GODDESS SHOT TRICK CrossOver video fix.

Automates all manual steps from the README:
1. Verifies (or downloads) the patched version.dll against SHA256SUMS.
2. Finds PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping.exe in CrossOver bottles.
3. Checks system32/version.dll export compatibility using source/pe.py.
4. Safeguards existing mods and backs up any prior Wine override.
5. Copies version.dll + version_real.dll and configures the per-EXE
   native,builtin Wine override via CrossOver's wine CLI.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = Path(__file__).resolve().parent
PATCH_DLL_PATH = ROOT_DIR / "version.dll"
SHA256SUMS_PATH = ROOT_DIR / "SHA256SUMS"
BACKUP_FILENAME = ".pukey-fix-backup.json"

GAME_NAME = "PUKEY GODDESS SHOT TRICK"
GAME_EXE_NAME = "PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping.exe"
GAME_SUBPATH = Path("PUKEY_GODDESS_SHOT_TRICK/Binaries/Win64") / GAME_EXE_NAME
TESTED_GAME_SHA256 = "498b3bd52c0a5b8131d474858ada084de1a419ed41862414fde3948dd8784297"
RELEASE_ZIP_URL = (
    "https://github.com/Litehubs/pukey-crossover-video-fix/"
    "releases/download/v0.1.0/PUKEY-CrossOver-video-fix.zip"
)
REG_KEY = rf"HKCU\Software\Wine\AppDefaults\{GAME_EXE_NAME}\DllOverrides"
LOG_REL_PATH = Path("drive_c/ue5-media-fix.log")

sys.path.insert(0, str(SOURCE_DIR))
import pe  # noqa: E402


class FixError(RuntimeError):
    """Raised for expected, user-actionable errors."""


@dataclass
class GameTarget:
    bottle_name: str
    bottle_dir: Path
    exe_path: Path

    @property
    def win64_dir(self) -> Path:
        return self.exe_path.parent

    @property
    def system32_version_dll(self) -> Path:
        return self.bottle_dir / "drive_c/windows/system32/version.dll"

    @property
    def backup_path(self) -> Path:
        return self.win64_dir / BACKUP_FILENAME


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_patch_sha256() -> str:
    if not SHA256SUMS_PATH.is_file():
        raise FixError(f"Missing SHA256SUMS file at {SHA256SUMS_PATH}")
    for line in SHA256SUMS_PATH.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and parts[1].lstrip("*") == "version.dll":
            return parts[0].lower()
    raise FixError("Could not find version.dll hash in SHA256SUMS")


def ensure_patch_dll() -> str:
    """Return the verified SHA-256 of version.dll, downloading if needed."""
    expected = expected_patch_sha256()
    if PATCH_DLL_PATH.is_file():
        actual = sha256_file(PATCH_DLL_PATH)
        if actual == expected:
            print("   OK: version.dll found and verified.")
            return expected
        print("   Existing version.dll hash did not match SHA256SUMS; re-downloading...")
    else:
        print("   version.dll is not in this folder yet. Downloading official release...")

    try:
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "release.zip"
            res = subprocess.run(
                ["curl", "-fsSL", "-o", str(zip_path), RELEASE_ZIP_URL],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                raise FixError(f"Download failed: {(res.stderr or res.stdout).strip()}")
            with zipfile.ZipFile(zip_path, "r") as zf:
                members = [m for m in zf.namelist() if m.endswith("/version.dll") or m == "version.dll"]
                if not members:
                    raise FixError("Downloaded archive did not contain version.dll.")
                extracted = Path(tmp) / "version.dll"
                with zf.open(members[0]) as src, extracted.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            actual = sha256_file(extracted)
            if actual != expected:
                raise FixError(
                    f"Downloaded version.dll failed checksum check (got {actual}, expected {expected})."
                )
            shutil.copy2(extracted, PATCH_DLL_PATH)
    except FixError:
        raise
    except Exception as exc:
        raise FixError(
            "Could not obtain version.dll automatically.\n"
            f"   Reason: {exc}\n"
            "   Download PUKEY-CrossOver-video-fix.zip from GitHub Releases and place\n"
            f"   version.dll next to Install Fix.command ({PATCH_DLL_PATH})."
        ) from exc

    print("   OK: Downloaded and verified version.dll.")
    return expected


def find_crossover_wine() -> Path:
    """Locate CrossOver's wine CLI binary."""
    candidates: list[str] = []
    for pattern in (
        "/Applications/CrossOver*.app",
        str(Path.home() / "Applications/CrossOver*.app"),
    ):
        candidates.extend(sorted(glob.glob(pattern)))

    # Prefer CrossOver.app over CrossOver Preview.app if both exist, or first match.
    candidates.sort(key=lambda p: (0 if Path(p).name == "CrossOver.app" else 1, p))

    for app in candidates:
        wine = Path(app) / "Contents/SharedSupport/CrossOver/bin/wine"
        if wine.is_file() and os.access(wine, os.X_OK):
            return wine

    # Spotlight fallback if installed outside /Applications.
    try:
        res = subprocess.run(
            ["mdfind", "kMDItemCFBundleIdentifier == 'com.codeweavers.CrossOver'"],
            capture_output=True,
            text=True,
            check=False,
        )
        for app in res.stdout.splitlines():
            wine = Path(app.strip()) / "Contents/SharedSupport/CrossOver/bin/wine"
            if wine.is_file() and os.access(wine, os.X_OK):
                return wine
    except OSError:
        pass

    raise FixError(
        "CrossOver was not found in /Applications or ~/Applications.\n"
        "   Make sure CrossOver is installed before running this fix."
    )


def discover_bottle_roots() -> list[Path]:
    """Find directories that store CrossOver bottles."""
    roots: list[Path] = []
    env_path = os.environ.get("CX_BOTTLE_PATH", "")
    for item in env_path.split(":"):
        if item.strip():
            roots.append(Path(item).expanduser())

    try:
        res = subprocess.run(
            ["defaults", "read", "com.codeweavers.CrossOver", "BottleDir"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            roots.append(Path(res.stdout.strip()).expanduser())
    except OSError:
        pass

    roots.append(Path.home() / "Library/Application Support/CrossOver/Bottles")

    unique: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        resolved = root.resolve() if root.exists() else root
        if resolved not in seen and root.is_dir():
            seen.add(resolved)
            unique.append(root)
    return unique


def list_bottles() -> list[Path]:
    bottles: list[Path] = []
    for root in discover_bottle_roots():
        for entry in sorted(root.iterdir()):
            if entry.is_dir() and (entry / "drive_c").is_dir():
                bottles.append(entry)
    return bottles


def resolve_windows_path(bottle_dir: Path, win_path: str) -> Path | None:
    """Translate a Windows path like C:\\Games\\SteamLibrary into a macOS Path."""
    cleaned = win_path.replace("\\\\", "\\").strip()
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", cleaned)
    if not m:
        return None
    drive, rest = m.group(1).lower(), m.group(2)
    drive_link = bottle_dir / "dosdevices" / f"{drive}:"
    if not drive_link.exists():
        if drive == "c":
            base = bottle_dir / "drive_c"
        else:
            return None
    else:
        base = Path(os.path.realpath(drive_link))

    cur = base
    for part in [p for p in re.split(r"[\\/]+", rest) if p]:
        nxt = cur / part
        if nxt.exists():
            cur = nxt
            continue
        # Case-insensitive fallback on case-sensitive volumes.
        if cur.is_dir():
            match = next((c for c in cur.iterdir() if c.name.lower() == part.lower()), None)
            if match is not None:
                cur = match
                continue
        return None
    return cur


def steam_library_dirs(bottle_dir: Path) -> list[Path]:
    """Find Steam library directories inside a CrossOver bottle."""
    steam_candidates = [
        bottle_dir / "drive_c/Program Files (x86)/Steam",
        bottle_dir / "drive_c/Program Files/Steam",
    ]
    libs: list[Path] = []
    seen: set[Path] = set()

    def add_lib(path: Path) -> None:
        if path.is_dir():
            r = path.resolve()
            if r not in seen:
                seen.add(r)
                libs.append(path)

    for steam_dir in steam_candidates:
        if not steam_dir.is_dir():
            continue
        add_lib(steam_dir)
        vdf = steam_dir / "steamapps/libraryfolders.vdf"
        if vdf.is_file():
            text = vdf.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(r'"path"\s+"([^"]+)"', text):
                resolved = resolve_windows_path(bottle_dir, match.group(1))
                if resolved is not None:
                    add_lib(resolved)
    return libs


def find_game_targets(bottle_filter: str | None = None) -> list[GameTarget]:
    """Locate PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping.exe across CrossOver bottles."""
    targets: list[GameTarget] = []
    for bottle in list_bottles():
        if bottle_filter and bottle.name.lower() != bottle_filter.lower():
            continue
        for lib in steam_library_dirs(bottle):
            exe = lib / "steamapps/common/PUKEY_GODDESS_SHOT_TRICK" / GAME_SUBPATH
            if exe.is_file():
                targets.append(GameTarget(bottle.name, bottle, exe))
                break
    return targets


def parse_user_path(raw: str) -> Path:
    text = raw.strip()
    try:
        tokens = shlex.split(text)
        if len(tokens) == 1:
            text = tokens[0]
    except ValueError:
        text = text.strip("'\"")
    return Path(text).expanduser()


def prompt_manual_target() -> GameTarget:
    """Interactive fallback if auto-detection cannot find the game."""
    print("\nCould not find PUKEY GODDESS SHOT TRICK automatically in your CrossOver bottles.")
    print("Tip: In Windows Steam, right-click the game -> Manage -> Browse local files.")

    while True:
        raw = input(
            f"\nDrag & drop the game folder (or {GAME_EXE_NAME}) here and press Return\n"
            "(or press Return to cancel): "
        )
        if not raw.strip():
            raise FixError("Cancelled — game folder was not provided.")
        p = parse_user_path(raw)
        candidates = [
            p,
            p / GAME_SUBPATH,
            p / "Binaries/Win64" / GAME_EXE_NAME,
            p / GAME_EXE_NAME,
        ]
        exe = next((c for c in candidates if c.is_file() and c.name == GAME_EXE_NAME), None)
        if exe is not None:
            break
        print(f"   Could not find {GAME_EXE_NAME} inside: {p}")

    # Infer bottle if the path is already inside a bottle's drive_c.
    for bottle in list_bottles():
        try:
            exe.resolve().relative_to(bottle.resolve())
            return GameTarget(bottle.name, bottle, exe)
        except ValueError:
            pass

    bottles = list_bottles()
    if not bottles:
        raise FixError("No CrossOver bottles were found.")
    if len(bottles) == 1:
        chosen = bottles[0]
    else:
        print("\nWhich CrossOver bottle do you use to run this game?")
        for idx, b in enumerate(bottles, 1):
            print(f"  {idx}. {b.name}")
        while True:
            ans = input("Enter number: ").strip()
            if ans.isdigit() and 1 <= int(ans) <= len(bottles):
                chosen = bottles[int(ans) - 1]
                break
            print("Please enter a valid number.")
    return GameTarget(chosen.name, chosen, exe)


def choose_target(targets: list[GameTarget], non_interactive: bool) -> GameTarget:
    if len(targets) == 1:
        return targets[0]
    if not targets:
        if non_interactive:
            raise FixError(
                f"Could not find {GAME_EXE_NAME} in any CrossOver bottle."
            )
        return prompt_manual_target()
    if non_interactive:
        names = ", ".join(t.bottle_name for t in targets)
        raise FixError(
            f"Found the game in multiple bottles ({names}). Pass --bottle <name>."
        )
    print("\nFound the game in multiple CrossOver bottles:")
    for idx, t in enumerate(targets, 1):
        print(f"  {idx}. {t.bottle_name} ({t.win64_dir})")
    while True:
        ans = input("Choose a bottle number [1]: ").strip() or "1"
        if ans.isdigit() and 1 <= int(ans) <= len(targets):
            return targets[int(ans) - 1]
        print("Please enter a valid number.")


def ensure_game_not_running() -> None:
    res = subprocess.run(
        ["pgrep", "-if", "PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        raise FixError(
            f"{GAME_NAME} appears to be running right now.\n"
            "   Please quit the game completely first, then run this again."
        )


def run_wine_reg(wine_bin: Path, bottle_dir: Path, reg_args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["CX_BOTTLE_PATH"] = str(bottle_dir.parent)
    return subprocess.run(
        [str(wine_bin), "--bottle", bottle_dir.name, "reg", *reg_args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def query_version_override(wine_bin: Path, bottle_dir: Path) -> str | None:
    res = run_wine_reg(wine_bin, bottle_dir, ["query", REG_KEY, "/v", "version"])
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        m = re.match(r"^\s*version\s+REG_SZ\s+(.+?)\s*$", line, re.IGNORECASE)
        if m:
            return m.group(1)
    return None


def set_version_override(wine_bin: Path, bottle_dir: Path, value: str) -> None:
    res = run_wine_reg(
        wine_bin,
        bottle_dir,
        ["add", REG_KEY, "/v", "version", "/t", "REG_SZ", "/d", value, "/f"],
    )
    if res.returncode != 0:
        raise FixError(
            "Failed to configure Wine DLL override via CrossOver.\n"
            f"   Details: {(res.stderr or res.stdout).strip()}"
        )


def delete_version_override(wine_bin: Path, bottle_dir: Path) -> bool:
    if query_version_override(wine_bin, bottle_dir) is None:
        return False
    res = run_wine_reg(wine_bin, bottle_dir, ["delete", REG_KEY, "/v", "version", "/f"])
    if res.returncode != 0:
        raise FixError(
            "Failed to remove Wine DLL override via CrossOver.\n"
            f"   Details: {(res.stderr or res.stdout).strip()}"
        )
    return True


def verify_exports_compatible(patch_dll: Path, system32_dll: Path) -> int:
    try:
        patch_exports = {name for _, name in pe.exports(str(patch_dll))}
        sys_exports = pe.exports(str(system32_dll))
    except (pe.PEError, OSError) as err:
        raise FixError(f"Could not read DLL exports: {err}") from err
    missing = [name for _, name in sys_exports if name not in patch_exports]
    if missing:
        raise FixError(
            "This bottle's system32/version.dll has exports that the prebuilt patch does not forward:\n"
            f"   Missing: {', '.join(missing)}\n"
            "   Rebuild version.dll from source using source/build-proxy.sh."
        )
    return len(sys_exports)


def inspect_fix_log(bottle_dir: Path) -> None:
    log_path = bottle_dir / LOG_REL_PATH
    if not log_path.is_file():
        print("   Video log: Not created yet (launch the game once in CrossOver to generate it).")
        return
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    pixel_lines = [ln for ln in lines if "there are pixels in it" in ln]
    frame_lines = [ln for ln in lines if "frames decoded so far" in ln]
    if pixel_lines:
        print(f"   Video log: SUCCESS — decoded H.264 frames with pixels ({frame_lines[-1].strip() if frame_lines else pixel_lines[0].strip()}).")
    else:
        print(f"   Video log: Found {log_path} ({len(lines)} lines), no decoded frame pixels logged yet.")


def read_backup(target: GameTarget) -> dict | None:
    if not target.backup_path.is_file():
        return None
    try:
        return json.loads(target.backup_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def print_banner(title: str) -> None:
    bar = "=" * 54
    print(f"\n{bar}\n  {title}\n{bar}")


def cmd_install(args: argparse.Namespace) -> None:
    print_banner(f"{GAME_NAME} - Video Fix Installer")
    ensure_game_not_running()

    print("\n1. Checking patch file (version.dll)...")
    patch_sha = ensure_patch_dll()

    print("\n2. Finding your game in CrossOver...")
    wine_bin = find_crossover_wine()
    targets = find_game_targets(args.bottle)
    target = choose_target(targets, args.yes)
    print(f"   Bottle:      {target.bottle_name}")
    print(f"   Game folder: {target.win64_dir}")

    exe_sha = sha256_file(target.exe_path)
    if exe_sha == TESTED_GAME_SHA256:
        print("   Game build:  Verified tested build.")
    else:
        print(
            "   Game build:  Differs from the tested build (game may have updated).\n"
            "                The patch adapts dynamically and should still work."
        )

    print("\n3. Checking safety & compatibility...")
    if not target.system32_version_dll.is_file():
        raise FixError(f"Missing bottle system32/version.dll at {target.system32_version_dll}")
    sys_sha = sha256_file(target.system32_version_dll)
    export_count = verify_exports_compatible(PATCH_DLL_PATH, target.system32_version_dll)
    print(f"   OK: system32/version.dll exports match ({export_count}/{export_count}).")

    dst_proxy = target.win64_dir / "version.dll"
    dst_real = target.win64_dir / "version_real.dll"
    existing_backup = read_backup(target)

    if dst_proxy.exists() and sha256_file(dst_proxy) != patch_sha:
        raise FixError(
            f"Found an existing version.dll in {target.win64_dir} that is NOT from this fix.\n"
            "   Stopping so your existing mod is preserved."
        )
    if dst_real.exists() and sha256_file(dst_real) != sys_sha and existing_backup is None:
        raise FixError(
            f"Found an existing version_real.dll in {target.win64_dir} that does not match this bottle.\n"
            "   Stopping so your existing files are preserved."
        )

    already_dlls = (
        dst_proxy.is_file()
        and sha256_file(dst_proxy) == patch_sha
        and dst_real.is_file()
        and sha256_file(dst_real) == sys_sha
    )
    print("\n4. Checking Wine configuration (this takes a few seconds)...", flush=True)
    current_override = query_version_override(wine_bin, target.bottle_dir)

    if already_dlls and current_override == "native,builtin":
        print("   OK: The video fix is already installed and active!")
        inspect_fix_log(target.bottle_dir)
        print_banner("Already Installed - Ready to Play")
        return

    print("\n5. Installing fix...")
    if existing_backup is None:
        backup_data = {
            "bottle_name": target.bottle_name,
            "patch_sha256": patch_sha,
            "real_sha256": sys_sha,
            "previous_version_override": current_override,
        }
        target.backup_path.write_text(json.dumps(backup_data, indent=2) + "\n", encoding="utf-8")

    if not dst_proxy.is_file() or sha256_file(dst_proxy) != patch_sha:
        shutil.copy2(PATCH_DLL_PATH, dst_proxy)
        if sha256_file(dst_proxy) != patch_sha:
            raise FixError("Copied version.dll failed verification.")
        print("   - Copied version.dll next to the game executable.")
    else:
        print("   - version.dll already up to date.")

    if not dst_real.is_file() or sha256_file(dst_real) != sys_sha:
        shutil.copy2(target.system32_version_dll, dst_real)
        if sha256_file(dst_real) != sys_sha:
            raise FixError("Copied version_real.dll failed verification.")
        print("   - Copied bottle's system32/version.dll -> version_real.dll.")
    else:
        print("   - version_real.dll already up to date.")

    if current_override != "native,builtin":
        set_version_override(wine_bin, target.bottle_dir, "native,builtin")
        print("   - Configured Wine DLL override: version = native,builtin (for this game only).")
    else:
        print("   - Wine DLL override already set to native,builtin.")

    print_banner("DONE! Fix Installed Successfully")
    print(
        "\nNext steps:\n"
        "  1. Open CrossOver and launch PUKEY GODDESS SHOT TRICK from Windows Steam.\n"
        "  2. Check that Femme Soule appears and the game continues after the first drink.\n"
        "  3. To undo anytime, double-click 'Uninstall Fix.command'.\n"
    )


def cmd_uninstall(args: argparse.Namespace) -> None:
    print_banner(f"{GAME_NAME} - Uninstall Video Fix")
    ensure_game_not_running()

    wine_bin = find_crossover_wine()
    targets = find_game_targets(args.bottle)
    if not targets:
        raise FixError("Could not find the game in your CrossOver bottles.")
    target = choose_target(targets, args.yes)

    print(f"\nBottle:      {target.bottle_name}")
    print(f"Game folder: {target.win64_dir}\n")

    backup = read_backup(target)
    expected_patch = expected_patch_sha256() if SHA256SUMS_PATH.is_file() else None
    sys_sha = sha256_file(target.system32_version_dll) if target.system32_version_dll.is_file() else None

    dst_proxy = target.win64_dir / "version.dll"
    dst_real = target.win64_dir / "version_real.dll"
    removed_any = False

    if dst_proxy.is_file():
        proxy_sha = sha256_file(dst_proxy)
        allowed = {h for h in (expected_patch, backup.get("patch_sha256") if backup else None) if h}
        if proxy_sha in allowed:
            dst_proxy.unlink()
            print("   - Removed version.dll.")
            removed_any = True
        else:
            print("   - Kept version.dll (does not match this fix — appears to be another mod).")

    if dst_real.is_file():
        real_sha = sha256_file(dst_real)
        allowed_real = {h for h in (sys_sha, backup.get("real_sha256") if backup else None) if h}
        if real_sha in allowed_real:
            dst_real.unlink()
            print("   - Removed version_real.dll.")
            removed_any = True
        else:
            print("   - Kept version_real.dll (does not match this bottle's system32/version.dll).")

    print("   - Updating Wine configuration (this takes a few seconds)...", flush=True)
    prev = backup.get("previous_version_override") if backup else None
    if prev:
        set_version_override(wine_bin, target.bottle_dir, prev)
        print(f"   - Restored previous Wine 'version' override: {prev}.")
        removed_any = True
    elif delete_version_override(wine_bin, target.bottle_dir):
        print("   - Removed Wine 'version' override.")
        removed_any = True

    if target.backup_path.is_file():
        target.backup_path.unlink()
        removed_any = True

    if removed_any:
        print_banner("DONE! Fix Cleanly Removed")
    else:
        print_banner("Nothing to Remove (Fix Was Not Installed)")


def cmd_status(args: argparse.Namespace) -> None:
    print_banner(f"{GAME_NAME} - Fix Status")
    wine_bin = find_crossover_wine()
    targets = find_game_targets(args.bottle)
    if not targets:
        raise FixError("Could not find the game in any CrossOver bottle.")

    patch_sha = expected_patch_sha256()
    for target in targets:
        print(f"\nBottle:      {target.bottle_name}")
        print(f"Game folder: {target.win64_dir}")
        dst_proxy = target.win64_dir / "version.dll"
        dst_real = target.win64_dir / "version_real.dll"
        sys_sha = sha256_file(target.system32_version_dll) if target.system32_version_dll.is_file() else None
        proxy_ok = dst_proxy.is_file() and sha256_file(dst_proxy) == patch_sha
        real_ok = dst_real.is_file() and sys_sha is not None and sha256_file(dst_real) == sys_sha
        override = query_version_override(wine_bin, target.bottle_dir)
        print(f"   version.dll:      {'OK' if proxy_ok else 'MISSING or DIFFERENT'}")
        print(f"   version_real.dll: {'OK' if real_ok else 'MISSING or MISMATCHED'}")
        print(f"   Wine override:    {override or '(not set)'}")
        inspect_fix_log(target.bottle_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{GAME_NAME} CrossOver fix manager")
    parser.add_argument("action", choices=["install", "uninstall", "status"])
    parser.add_argument("--bottle", help="CrossOver bottle name")
    parser.add_argument("--yes", action="store_true", help="Non-interactive mode")
    parser.add_argument("--pause", action="store_true", help="Wait for Return before exiting")
    args = parser.parse_args()

    exit_code = 0
    try:
        if args.action == "install":
            cmd_install(args)
        elif args.action == "uninstall":
            cmd_uninstall(args)
        else:
            cmd_status(args)
    except FixError as err:
        print(f"\nERROR: {err}\n", file=sys.stderr)
        exit_code = 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        exit_code = 1

    if args.pause:
        try:
            input("\nPress Return to close this window...")
        except EOFError:
            pass
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
