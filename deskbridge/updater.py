"""Auto-update manager for DeskBridge, backed by GitHub Releases."""
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("deskbridge.updater")

GITHUB_REPO = "sumitcodesafari/deskbridge"
RELEASE_URLS = (
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/latest",
    f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
)


def expected_asset_name():
    if sys.platform == "win32":
        return "DeskBridge-Windows.exe"
    if sys.platform == "darwin":
        arch = platform.machine().lower()
        return "DeskBridge-Mac-arm64.tar.gz" if arch in ("arm64", "aarch64") else "DeskBridge-Mac-x64.tar.gz"
    return None


def _parse_iso(ts):
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _local_build_time():
    if getattr(sys, "frozen", False):
        try:
            return Path(sys.executable).stat().st_mtime
        except OSError:
            pass
    return time.time()


class UpdateManager:
    def __init__(self, config, on_quit):
        self.config = config
        self.on_quit = on_quit
        self.state_path = config.path.with_name("update-state.json")
        self._lock = threading.Lock()
        self._info = {
            "available": False,
            "checking": False,
            "downloading": False,
            "downloadProgress": 0,
            "installing": False,
            "ignored": False,
            "assetName": None,
            "assetSize": None,
            "downloadUrl": None,
            "publishedAt": None,
            "releaseName": None,
            "releaseNotes": None,
            "assetUpdatedAt": None,
            "error": None,
            "lastCheckedAt": None,
        }

    def status(self):
        with self._lock:
            return dict(self._info)

    def _emit(self, **patch):
        with self._lock:
            self._info.update(patch)
            return dict(self._info)

    def _read_state(self):
        try:
            raw = self.state_path.read_text(encoding="utf-8-sig")
            return json.loads(raw)
        except (OSError, ValueError):
            return {}

    def _write_state(self, **patch):
        state = self._read_state()
        state.update(patch)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        return state

    def start_background_check(self, delay=3.0):
        if not self.config["auto_update"]:
            return
        def _delayed():
            time.sleep(delay)
            if self.config["auto_update"]:
                self.check_for_updates()
        threading.Thread(target=_delayed, daemon=True).start()

    def check_async(self):
        with self._lock:
            if self._info["checking"] or self._info["downloading"] or self._info["installing"]:
                return dict(self._info)
        threading.Thread(target=self.check_for_updates, daemon=True).start()
        return self.status()

    def install_async(self):
        with self._lock:
            if not self._info["downloadUrl"] or not self._info["assetName"]:
                raise ValueError("No update available to download.")
            if self._info["downloading"] or self._info["installing"]:
                return dict(self._info)
        threading.Thread(target=self.download_and_install, daemon=True).start()
        return self.status()

    def check_for_updates(self):
        with self._lock:
            if self._info["checking"] or self._info["downloading"] or self._info["installing"]:
                return dict(self._info)
        expected = expected_asset_name()
        if not expected:
            return self._emit(
                checking=False, available=False,
                error="Auto-update is only supported on Windows and macOS.",
                lastCheckedAt=int(time.time() * 1000),
            )
        self._emit(checking=True, error=None)
        try:
            release = self._fetch_release()
            assets = release.get("assets") or []
            asset = next((a for a in assets if a.get("name") == expected), None)
            if not asset:
                return self._emit(
                    checking=False, available=False,
                    error=f"No release asset found for {expected}",
                    lastCheckedAt=int(time.time() * 1000),
                )
            state = self._read_state()
            updated_at = asset.get("updated_at") or release.get("published_at") or ""
            asset_time = _parse_iso(updated_at)
            installed_at = state.get("installedUpdatedAt")
            if installed_at:
                is_newer = updated_at != installed_at and asset_time > _parse_iso(installed_at)
            else:
                is_newer = asset_time > _local_build_time() + 15 * 60
            ignored = bool(state.get("ignoredUpdatedAt") and state["ignoredUpdatedAt"] == updated_at)
            return self._emit(
                checking=False,
                available=is_newer,
                ignored=ignored if is_newer else False,
                assetName=asset.get("name"),
                assetSize=asset.get("size"),
                downloadUrl=asset.get("browser_download_url"),
                publishedAt=release.get("published_at") or updated_at,
                releaseName=release.get("name") or "DeskBridge Latest",
                releaseNotes=release.get("body") or "Latest build for Windows and macOS.",
                assetUpdatedAt=updated_at,
                error=None,
                lastCheckedAt=int(time.time() * 1000),
            )
        except Exception as err:
            log.info("update check failed: %r", err)
            return self._emit(
                checking=False,
                error=str(err),
                lastCheckedAt=int(time.time() * 1000),
            )

    def _fetch_release(self):
        last_err = None
        for url in RELEASE_URLS:
            req = urllib.request.Request(url, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "DeskBridge-Updater",
            })
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                last_err = err
                if err.code == 404:
                    continue
                raise RuntimeError(f"GitHub API returned {err.code}") from err
        raise RuntimeError(f"GitHub release not found ({last_err})")

    def ignore_update(self):
        updated_at = self.status().get("assetUpdatedAt")
        if updated_at:
            self._write_state(ignoredUpdatedAt=updated_at)
        return self._emit(ignored=True)

    def download_and_install(self):
        info = self.status()
        url, asset_name = info.get("downloadUrl"), info.get("assetName")
        if not url or not asset_name:
            return self._emit(error="No update available to download.")
        if info.get("downloading") or info.get("installing"):
            return info

        self._emit(downloading=True, downloadProgress=0, error=None)
        temp_file = Path(tempfile.gettempdir()) / f"deskbridge-update-{int(time.time() * 1000)}-{asset_name}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "DeskBridge-Updater"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get("Content-Length") or info.get("assetSize") or 0)
                received = 0
                last_pct = -1
                with open(temp_file, "wb") as out:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                        received += len(chunk)
                        if total > 0:
                            pct = min(100, round((received / total) * 100))
                            if pct != last_pct:
                                last_pct = pct
                                self._emit(downloadProgress=pct)

            self._emit(downloading=False, downloadProgress=100, installing=True)
            next_state_json = (
                json.dumps({"installedUpdatedAt": info["assetUpdatedAt"]}, indent=2)
                if info.get("assetUpdatedAt") else ""
            )

            if not getattr(sys, "frozen", False):
                raise RuntimeError(f"In-app install requires the packaged app. Downloaded to: {temp_file}")

            if sys.platform == "win32":
                self._install_windows(temp_file, next_state_json)
            elif sys.platform == "darwin":
                self._install_mac(temp_file, next_state_json)
            else:
                raise RuntimeError("Unsupported platform for auto-install.")
            return self.status()
        except Exception as err:
            if getattr(sys, "frozen", False):
                temp_file.unlink(missing_ok=True)
            return self._emit(downloading=False, installing=False, error=str(err))

    def _install_windows(self, downloaded_exe, next_state_json):
        target_exe = Path(sys.executable)
        script_path = Path(tempfile.gettempdir()) / f"deskbridge-apply-{int(time.time() * 1000)}.ps1"
        log_path = Path(tempfile.gettempdir()) / "deskbridge-updater.log"

        esc = lambda p: str(p).replace("'", "''")
        lines = [
            "$ErrorActionPreference = 'Continue'",
            f"$pidToWait = {os.getpid()}",
            "while (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) { Start-Sleep -Milliseconds 300 }",
            "$copied = $false",
            "for ($i = 0; $i -lt 50; $i++) {",
            "  try {",
            f"    Copy-Item -LiteralPath '{esc(downloaded_exe)}' -Destination '{esc(target_exe)}' -Force -ErrorAction Stop",
            "    $copied = $true",
            "    break",
            "  } catch {",
            f"    if ($i -eq 49) {{ Add-Content -LiteralPath '{esc(log_path)}' -Value \"$(Get-Date) Copy failed: $_\" }}",
            "    Start-Sleep -Milliseconds 400",
            "  }",
            "}",
            "if ($copied) {",
        ]
        if next_state_json:
            lines.append(
                f"  [System.IO.File]::WriteAllText('{esc(self.state_path)}', '{esc(next_state_json)}', (New-Object System.Text.UTF8Encoding $false))"
            )
        lines += [
            f"  Remove-Item -LiteralPath '{esc(downloaded_exe)}' -Force -ErrorAction SilentlyContinue",
            f"  Start-Process -FilePath '{esc(target_exe)}'",
            "}",
        ]
        script_path.write_text("\r\n".join(lines), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
             "-File", str(script_path)],
            creationflags=flags,
            close_fds=True,
        )
        threading.Timer(0.2, self.on_quit).start()

    def _install_mac(self, downloaded_archive, next_state_json):
        exe = str(Path(sys.executable).resolve())
        marker = ".app/Contents/MacOS/"
        idx = exe.find(marker)
        target_app = Path(exe[:idx + 4]) if idx != -1 else Path("/Applications/DeskBridge.app")

        extract_dir = Path(tempfile.gettempdir()) / f"deskbridge-extract-{int(time.time() * 1000)}"
        extract_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["tar", "-xzf", str(downloaded_archive), "-C", str(extract_dir)], check=True)
        source_app = extract_dir / "DeskBridge.app"
        if not source_app.exists():
            raise RuntimeError("DeskBridge.app not found inside downloaded archive.")

        state_cmd = ""
        if next_state_json:
            state_cmd = f"cat <<'EOF' > \"{self.state_path}\"\n{next_state_json}\nEOF"

        script = "\n".join(filter(None, [
            f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.3; done",
            f"rm -rf \"{target_app}\"",
            f"ditto \"{source_app}\" \"{target_app}\"",
            f"xattr -cr \"{target_app}\" || true",
            state_cmd,
            f"rm -rf \"{extract_dir}\" \"{downloaded_archive}\"",
            f"open \"{target_app}\"",
        ]))
        subprocess.Popen(["/bin/sh", "-c", script], start_new_session=True, close_fds=True)
        threading.Timer(0.2, self.on_quit).start()
