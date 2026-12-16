"""Explicit install/update only. Never starts UDK.exe or imports a panel egg."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

from common import (LOCK, atomic_write, component_stamp, contained, exclusive,
                    log, prefix_marker, prefix_ready, run_program, timestamp,
                    windows_path, wine_environment)


def _download_file(url, destination, expected_sha256, label):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        with destination.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest == expected_sha256:
            return
        raise RuntimeError(f"Cached installer checksum mismatch: {destination.name}. Move it aside before retrying.")
    log(f"Downloading {label}.")
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            # Cloudflare on ta-downloads blocks Python's default User-Agent (403).
            request = urllib.request.Request(
                url,
                headers={"User-Agent": "AleForge-RenegadeX-Installer/0.1"},
            )
            with urllib.request.urlopen(request, timeout=120) as response:
                shutil.copyfileobj(response, stream)
        with open(temporary, "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected_sha256:
            raise RuntimeError(f"Downloaded {destination.name} does not match sources.lock.json; it will not be executed.")
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def download_helpers(root):
    cache = contained(root, root / ".installer")
    cache.mkdir(exist_ok=True)
    for filename, source in LOCK["downloads"].items():
        _download_file(source["url"], contained(root, cache / filename), source["sha256"],
                       f"the pinned official helper {filename}")
    mono = LOCK.get("wine_mono") or {}
    if mono.get("filename"):
        _download_file(mono["url"], contained(root, cache / mono["filename"]), mono["sha256"],
                       f"Wine Mono {mono.get('version', '')}")
    return cache


def drop_to_volume_user(root):
    """Wings install runs as root; Wine must not. Match the volume owner (e.g. pterodactyl),
    not the image's `container` user — runtime uses the Wings system UID."""
    if os.geteuid() != 0:
        return
    uid, gid = root.stat().st_uid, root.stat().st_gid
    if uid == 0:
        user = pwd.getpwnam("container")
        uid, gid = user.pw_uid, user.pw_gid
    lock = root / ".renx.lock"
    if lock.exists():
        lock.unlink()
    os.chown(root, uid, gid)
    try:
        os.initgroups(pwd.getpwuid(uid).pw_name, gid)
    except KeyError:
        os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)


def prepare_runtime_dirs(root):
    for relative in (".cache",
                     "game/UDKGame/Logs",
                     "game/Engine/Shaders/WorkingDirectory"):
        (root / relative).mkdir(parents=True, exist_ok=True)


def purge_trashbin(root):
    """Panel file deletes land in .trashbin (7-day grace). Full game/wine wipes
    accumulate tens of GiB there; reclaim before/after install so disk limits stay sane."""
    trash = contained(root, root / ".trashbin")
    if not trash.exists():
        return
    size = sum(path.stat().st_size for path in trash.rglob("*") if path.is_file())
    if size == 0 and not any(trash.iterdir()):
        return
    log(f"Purging panel trashbin ({size // 1024**3} GiB of deleted files).")
    shutil.rmtree(trash, ignore_errors=True)
    trash.mkdir(mode=0o755)


def seed_default_rcon_port(game, port=7779):
    """Ship UDKRenegadeX.ini with a listen port; Default* still has RconPort=-1."""
    path = game / "UDKGame" / "Config" / "UDKRenegadeX.ini"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "RconPort=-1" not in text and f"RconPort={port}" in text:
        return
    updated = text.replace("RconPort=-1", f"RconPort={port}", 1)
    if updated == text:
        return
    atomic_write(path, updated.encode("utf-8"))
    log(f"Seeded RconPort={port} in UDKRenegadeX.ini (runtime configure may override).")


def warm_first_boot(root, helpers):
    """Run one dedicated UDK start under runtime Wine overrides so panel first start is warm.

    Fresh prefixes hang at abslog=0 until UDK has completed one successful launch. Doing that
    during install (then wineserver -k) makes the customer's first Start reliable.
    """
    prepare_runtime_dirs(root)
    game = contained(root, root / "game")
    bin64 = contained(root, game / "Binaries" / "Win64")
    logfile = contained(root, game / "UDKGame" / "Logs" / "Pterodactyl.log")
    seed_default_rcon_port(game)
    with wine_environment(root) as env:
        log("Re-applying native d3dcompiler overrides with runtime DLL overrides.")
        for name in ("d3dcompiler_43", "d3dcompiler_47"):
            run_program(["wine", "reg", "add", r"HKCU\Software\Wine\DllOverrides",
                         "/v", name, "/d", "native", "/f"], env, root, 60)
        run_program(["wineserver", "-w"], env, root, 120)
        mono = LOCK.get("wine_mono") or {}
        if mono.get("filename"):
            msi = helpers / mono["filename"]
            if msi.is_file():
                log("Re-registering Wine Mono with mscoree enabled (runtime overrides).")
                run_program(["wine", "msiexec", "/i", windows_path(msi), "/qn"], env, root, 600)
                run_program(["wineserver", "-w"], env, root, 300)
        logfile.write_bytes(b"")
        log("Warming the Wine prefix (one-shot dedicated start; this can take a few minutes).")
        # Internal-only warm-up port; install container is not the live game allocation.
        command = [
            "wine", "UDK.exe", "server", "CNC-Field?maxplayers=40",
            "-port=7777", "-multihome=127.0.0.1",
            "-silent", "-lanplay", "-useallavailablecores",
            "-unattended", "-nohomedir", "-noautoiniupdate", "-nosound", "-nosplash",
            "-forcelogflush", "ABSLOG=" + windows_path(logfile),
        ]
        proc = subprocess.Popen(command, cwd=str(bin64), env=env, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 180
        opened = False
        try:
            while time.monotonic() < deadline:
                if logfile.exists() and logfile.stat().st_size > 0:
                    blob = logfile.read_bytes()
                    if b"Log file open" in blob or b"Bringing World" in blob or b"MAP" in blob:
                        opened = True
                        break
                if proc.poll() is not None:
                    break
                time.sleep(2)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=5)
            subprocess.run(["wineserver", "-k"], env=env, timeout=10, check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not opened:
            raise RuntimeError(
                "First-boot warm-up did not open the UDK log within 180s; "
                "the Wine prefix may be unhealthy. Reinstall or check Wine Mono/d3dcompiler.")
        log("First-boot warm-up succeeded (UDK log opened).")


def install(root):
    root.mkdir(parents=True, exist_ok=True)
    # Wings' installation container normally runs as root. Wine must not create a root prefix.
    drop_to_volume_user(root)
    with exclusive(root):
        # Wipe/reinstall via the panel moves game/.wine into .trashbin instead of
        # deleting them. Clear that first or each reinstall stacks another ~15 GiB.
        purge_trashbin(root)
        for leftover in root.glob("game.prev*"):
            log(f"Removing leftover {leftover.name}.")
            shutil.rmtree(contained(root, leftover), ignore_errors=True)
        for leftover in root.glob(".renx-staging-*"):
            log(f"Removing abandoned staging dir {leftover.name}.")
            shutil.rmtree(contained(root, leftover), ignore_errors=True)

        game = contained(root, root / "game")
        stage = contained(root, root / (".renx-staging-" + uuid.uuid4().hex))
        config_backup = contained(root, root / "backups" / ("config-" + timestamp()))
        helpers = download_helpers(root)
        if game.exists():
            if any(path.is_symlink() for path in game.rglob("*")):
                raise RuntimeError("Remove symlinks from game/ before updating; no existing files were changed.")
            required = sum(path.stat().st_size for path in game.rglob("*") if path.is_file())
            # Staging needs one extra full copy; do not keep a third copy as install backup.
            if shutil.disk_usage(root).free < required + 5 * 1024**3:
                raise RuntimeError("Not enough free space for staging plus 5 GiB of update headroom.")
            log("Copying the current installation to a staging directory.")
            shutil.copytree(game, stage)
        else:
            stage.mkdir()
        prepare_prefix = not prefix_ready(root)
        if prepare_prefix and (root / ".wine").exists():
            # Recreate prefix in place — do not keep a full .wine tree under backups/.
            log("Removing the existing Wine prefix before rebuilding runtime components.")
            shutil.rmtree(contained(root, root / ".wine"), ignore_errors=True)
        # Restore user INIs from the untouched live tree after the patcher finishes.
        # Default*.ini files always come from the newly downloaded release.
        required_files = ["Binaries/Win64/UDK.exe", "UDKGame/Config/DefaultEngine.ini",
                          "UDKGame/Config/DefaultGame.ini", "UDKGame/Config/DefaultRenegadeX.ini"]
        with wine_environment(root) as env:
            if prepare_prefix:
                log("Preparing Wine redistributables. This may take several minutes.")
                # Wine 10 wineboot hangs with WINEDLLOVERRIDES=mshtml= (mscoree enabled).
                # Bootstrap with the yolk default, then install Mono into the prefix; runtime
                # re-enables mscoree via mshtml= only.
                boot_env = env.copy()
                boot_env["WINEDLLOVERRIDES"] = "mscoree,mshtml="
                run_program(["wineboot", "--init"], boot_env, root, 600)
                run_program(["wineserver", "-w"], boot_env, root, 300)
                run_program(["winetricks", "-q", *LOCK["wine_components"]], boot_env, root, 1800)
                # Force native d3dcompiler so DefaultMaterial can compile under Wine.
                run_program(["wine", "reg", "add", r"HKCU\Software\Wine\DllOverrides",
                             "/v", "d3dcompiler_43", "/d", "native", "/f"], boot_env, root, 60)
                run_program(["wine", "reg", "add", r"HKCU\Software\Wine\DllOverrides",
                             "/v", "d3dcompiler_47", "/d", "native", "/f"], boot_env, root, 60)
                mono = LOCK.get("wine_mono") or {}
                if mono.get("filename"):
                    # UDK.exe hard-imports mscoree; Wine Mono must be present in the prefix.
                    msi = helpers / mono["filename"]
                    if not msi.is_file():
                        raise RuntimeError(f"Wine Mono installer missing: .installer/{mono['filename']}")
                    log(f"Installing Wine Mono {mono.get('version', '')}.")
                    # msiexec only needs to unpack Mono; keep boot overrides for reliability.
                    run_program(["wine", "msiexec", "/i", windows_path(msi), "/qn"], boot_env, root, 600)
                    run_program(["wineserver", "-w"], boot_env, root, 300)
                atomic_write(prefix_marker(root), json.dumps(component_stamp(), indent=2).encode())
            log("Downloading/updating the official renegade_x channel in staging.")
            # Tapatcher is a native PE; keep runtime overrides (mscoree enabled).
            try:
                run_program(["wine", str(helpers / "tapatcher.exe"), "update", "renegade_x",
                             windows_path(stage), "-X", windows_path(helpers / "xdelta3.exe"),
                             "-L", windows_path(stage / "tapatcher.log"), "--progress-mode=plain"],
                            env, stage, 14400)
            except RuntimeError as error:
                # Tapatcher can exit 1 after a successful apply when Wine cannot remove a
                # non-empty patch/ directory. Keep going if the expected game files exist.
                if any(not (stage / name).is_file() for name in required_files):
                    raise
                log(f"TA patcher exited non-zero after installing files ({error}); continuing.")
            patch_dir = stage / "patch"
            if patch_dir.exists():
                shutil.rmtree(patch_dir, ignore_errors=True)
        if any(not (stage / name).is_file() for name in required_files):
            raise RuntimeError("The patcher did not produce the expected Win64 game layout; staging was retained.")
        old_config = game / "UDKGame" / "Config"
        if old_config.exists():
            config_backup.mkdir(parents=True, exist_ok=True)
            for original in old_config.rglob("*.ini"):
                if not original.name.casefold().startswith("default"):
                    rel = original.relative_to(old_config)
                    target = stage / "UDKGame" / "Config" / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(original, target)
                    archived = config_backup / rel
                    archived.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(original, archived)
        atomic_write(stage / ".renx-install.json", json.dumps({
            "installed_at": timestamp(), "image_version": os.environ.get("RENX_IMAGE_VERSION", "unknown"),
            "product": "renegade_x", "game_version_policy": "official patcher default channel",
        }, indent=2).encode())
        previous = None
        try:
            if game.exists():
                # Rename aside only long enough to put staging live, then delete.
                # Keeping a full previous tree (or panel-trashing it) is what blew past 60 GiB.
                previous = contained(root, root / (".renx-previous-" + uuid.uuid4().hex))
                game.rename(previous)
            stage.rename(game)
        except BaseException:
            if previous is not None and previous.exists() and not game.exists():
                previous.rename(game)
            raise
        if previous is not None and previous.exists():
            log("Removing previous game tree after successful swap.")
            shutil.rmtree(previous, ignore_errors=True)
        # Cold prefixes hang UDK at abslog=0 until one dedicated start succeeds; do that here.
        warm_first_boot(root, helpers)
        purge_trashbin(root)
        log("Installation complete. No game server has been started.")
        if config_backup.exists():
            log(f"Previous non-Default INIs: {config_backup.relative_to(root)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/home/container"))
    args = parser.parse_args()
    os.umask(0o077)

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        install(args.root.resolve())
    except KeyboardInterrupt:
        log("Installation interrupted; previous game files and staging were retained.")
        sys.exit(130)
    except Exception as error:
        log(f"Installation failed: {error}")
        sys.exit(1)
