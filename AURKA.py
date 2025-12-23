"""Cross-platform browser data migration helper (Windows export -> Linux import).

This CLI supports Chrome/Edge/Brave (Chromium-based) and Firefox. Run `export` on
Windows to produce an encrypted archive, then `import` on Linux to restore
profiles and drop decrypted password/cookie CSV/JSON alongside for manual import
when OS keychain differences block direct reuse.
"""

from __future__ import annotations

import argparse
import base64
import configparser
import dataclasses
import getpass
import hashlib
import json
import logging
import os
import platform
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("aurka")


# =============================================================================
# USER-FRIENDLY ERROR MESSAGES WITH AUTO-FIX
# =============================================================================

class UserError(Exception):
	"""Exception with a user-friendly message and suggested fix."""
	def __init__(self, message: str, suggestion: str = "", details: str = ""):
		self.message = message
		self.suggestion = suggestion
		self.details = details
		super().__init__(message)


def ask_yes_no(prompt: str, default: bool = True) -> bool:
	"""Ask user a yes/no question. Returns True for yes, False for no."""
	suffix = " [Y/n]: " if default else " [y/N]: "
	while True:
		response = input(prompt + suffix).strip().lower()
		if response == "":
			return default
		if response in ("y", "yes"):
			return True
		if response in ("n", "no"):
			return False
		print("  Please enter 'y' for yes or 'n' for no.")


def auto_install_package(package_name: str) -> bool:
	"""Attempt to install a Python package automatically."""
	import subprocess
	print()
	print(f"  🔧 Installing {package_name}...")
	print()
	try:
		# Try pip install
		result = subprocess.run(
			[sys.executable, "-m", "pip", "install", package_name],
			capture_output=True,
			text=True,
			timeout=120
		)
		if result.returncode == 0:
			print(f"  ✅ Successfully installed {package_name}!")
			print()
			print("  Please run your command again.")
			print()
			return True
		else:
			print(f"  ❌ Failed to install. Error: {result.stderr[:200]}")
			return False
	except subprocess.TimeoutExpired:
		print("  ❌ Installation timed out. Please try manually:")
		print(f"     pip install {package_name}")
		return False
	except Exception as e:
		print(f"  ❌ Could not install: {e}")
		return False


def auto_kill_browsers(browser_names: List[str]) -> bool:
	"""Attempt to close running browsers."""
	if psutil is None:
		return False
	
	print()
	print("  🔧 Closing browsers...")
	print()
	
	killed = []
	for proc in psutil.process_iter(["name", "pid"]):
		try:
			pname = proc.info.get("name", "").lower()
			for b in BROWSERS:
				if pname in {p.lower() for p in b.process_names}:
					proc.terminate()
					killed.append(pname)
		except (psutil.NoSuchProcess, psutil.AccessDenied):
			continue
	
	if killed:
		# Wait a moment for processes to close
		time.sleep(2)
		print(f"  ✅ Closed: {', '.join(set(killed))}")
		print()
		return True
	return False


def find_similar_files(target: str, directory: Path) -> List[str]:
	"""Find files with similar names in the directory."""
	target_lower = target.lower()
	similar = []
	try:
		for f in directory.iterdir():
			if f.is_file():
				fname = f.name.lower()
				# Check for .bin files or files containing 'aurka' or 'backup'
				if fname.endswith(".bin") or "aurka" in fname or "backup" in fname:
					similar.append(f.name)
				# Check for similar spelling (simple check)
				elif target_lower[:4] in fname or fname[:4] in target_lower:
					similar.append(f.name)
	except (PermissionError, OSError):
		pass
	return similar[:5]  # Return max 5 suggestions


def friendly_error_with_autofix(
	error_key: str,
	details: str = "",
	can_fix: bool = False,
	fix_func: Optional[Callable[[], bool]] = None,
	fix_prompt: str = "Would you like me to try to fix this?",
) -> None:
	"""Print error message with option to auto-fix."""
	err = ERROR_MESSAGES.get(error_key, {})
	message = err.get("message", "An error occurred.")
	suggestion = err.get("suggestion", "")
	
	print()
	print("=" * 60)
	print("  ❌ ERROR")
	print("=" * 60)
	print()
	print(f"  {message}")
	print()
	
	if can_fix and fix_func:
		print("  🔧 AUTO-FIX AVAILABLE")
		print()
		if ask_yes_no(f"  {fix_prompt}"):
			if fix_func():
				# Fix succeeded - don't show manual instructions
				print("=" * 60)
				sys.exit(0)
			# Fix failed - show manual instructions
			print()
			print("  Auto-fix didn't work. Try manually:")
			print()
	
	if suggestion:
		print("  💡 How to fix:")
		for line in suggestion.split("\n"):
			print(f"     {line}")
		print()
	if details:
		print("  📋 Technical details:")
		print(f"     {details}")
		print()
	print("=" * 60)
	sys.exit(1)


def friendly_error(message: str, suggestion: str = "", details: str = "") -> None:
	"""Print a user-friendly error message and exit."""
	print()
	print("=" * 60)
	print("  ❌ ERROR")
	print("=" * 60)
	print()
	print(f"  {message}")
	print()
	if suggestion:
		print("  💡 How to fix:")
		for line in suggestion.split("\n"):
			print(f"     {line}")
		print()
	if details:
		print("  📋 Technical details:")
		print(f"     {details}")
		print()
	print("=" * 60)
	sys.exit(1)


ERROR_MESSAGES = {
	"no_cryptography": {
		"message": "The 'cryptography' package is not installed.",
		"suggestion": "Run this command to install it:\n\npip install cryptography\n\nOr if using a virtual environment:\npython -m pip install cryptography",
	},
	"archive_not_found": {
		"message": "The backup file was not found.",
		"suggestion": "Check that you typed the filename correctly.\nMake sure you're in the right folder (use 'cd' to change folders).\n\nExample: python AURKA.py import my-backup.bin",
	},
	"wrong_passphrase": {
		"message": "Wrong password or the file is corrupted.",
		"suggestion": "Try again with the correct password.\nIf you forgot your password, unfortunately the backup cannot be opened.\n\nIf you didn't set a password, just press Enter when asked.",
	},
	"wrong_platform_export": {
		"message": "Export only works on Windows.",
		"suggestion": "You're trying to export on Linux/Mac.\nExport is for copying data FROM Windows.\n\nIf you want to restore a backup, use 'import' instead:\npython3 AURKA.py import your-backup.bin",
	},
	"wrong_platform_import": {
		"message": "Import only works on Linux.",
		"suggestion": "You're trying to import on Windows.\nImport is for restoring data TO Linux.\n\nIf you want to create a backup, use 'export' instead:\npython AURKA.py export --archive my-backup.bin",
	},
	"browsers_running": {
		"message": "Some browsers are still running.",
		"suggestion": "Close ALL browser windows completely, then try again.\n\nOn Windows: Check the system tray (bottom right) and close any browser icons.\nOn Linux: Run 'killall chrome brave firefox' to force close.",
	},
	"no_browsers_found": {
		"message": "No browser data was found on this computer.",
		"suggestion": "Make sure you have Chrome, Edge, Brave, or Firefox installed.\nThe browsers need to have been used at least once to have data.",
	},
	"permission_denied": {
		"message": "Permission denied - cannot access files.",
		"suggestion": "Try running the command with administrator/sudo privileges:\n\nWindows: Right-click terminal -> 'Run as administrator'\nLinux: sudo python3 AURKA.py ...",
	},
	"disk_full": {
		"message": "Not enough disk space.",
		"suggestion": "Free up some disk space and try again.\nThe backup file and temporary files need space roughly 2x the browser data size.",
	},
	"corrupted_archive": {
		"message": "The backup file is corrupted or invalid.",
		"suggestion": "The file may have been damaged during transfer.\nTry copying it again from the original location.\n\nIf the problem persists, you may need to create a new backup.",
	},
	"integrity_failed": {
		"message": "Integrity check failed - files may be corrupted.",
		"suggestion": "Some files in the backup don't match their checksums.\nThis can happen if the file was modified or partially downloaded.\n\nTry transferring the backup file again.",
	},
}


# =============================================================================
# REQUIREMENTS ENGINE - Check and auto-install dependencies
# =============================================================================

REQUIRED_PACKAGES = [
	{
		"name": "cryptography",
		"import_name": "cryptography",
		"required": True,  # Must have for core functionality
		"description": "Encryption/decryption of browser data",
	},
	{
		"name": "psutil",
		"import_name": "psutil",
		"required": False,  # Optional but recommended
		"description": "Detect running browsers and auto-close them",
	},
	{
		"name": "secretstorage",
		"import_name": "secretstorage",
		"required": False,  # Optional - only needed on Linux with keyring
		"description": "Access GNOME Keyring for proper cookie encryption (Linux)",
		"linux_only": True,
	},
]


def check_package_installed(import_name: str) -> bool:
	"""Check if a Python package is importable."""
	try:
		__import__(import_name)
		return True
	except ImportError:
		return False


def check_requirements(auto_fix: bool = True) -> bool:
	"""Check if all required packages are installed.
	
	Args:
		auto_fix: If True, offer to install missing packages automatically.
	
	Returns:
		True if all required packages are available, False otherwise.
	"""
	missing_required = []
	missing_optional = []
	is_linux = platform.system() == "Linux"
	
	for pkg in REQUIRED_PACKAGES:
		# Skip Linux-only packages on Windows
		if pkg.get("linux_only", False) and not is_linux:
			continue
		if not check_package_installed(pkg["import_name"]):
			if pkg["required"]:
				missing_required.append(pkg)
			else:
				missing_optional.append(pkg)
	
	# If nothing is missing, we're good
	if not missing_required and not missing_optional:
		return True
	
	# Show status
	print()
	print("=" * 60)
	print("  🔍 AURKA - Requirements Check")
	print("=" * 60)
	print()
	
	if missing_required:
		print("  ❌ Missing REQUIRED packages:")
		for pkg in missing_required:
			print(f"     • {pkg['name']} - {pkg['description']}")
		print()
	
	if missing_optional:
		print("  ⚠️  Missing OPTIONAL packages (recommended):")
		for pkg in missing_optional:
			print(f"     • {pkg['name']} - {pkg['description']}")
		print()
	
	if auto_fix:
		all_missing = missing_required + missing_optional
		
		if ask_yes_no("  Would you like me to install missing packages?"):
			print()
			success_count = 0
			fail_count = 0
			
			for pkg in all_missing:
				if auto_install_package(pkg["name"]):
					success_count += 1
				else:
					fail_count += 1
			
			print()
			if fail_count == 0:
				print("  ✅ All packages installed successfully!")
				print()
				print("  Please restart the program for changes to take effect.")
				print()
				print("=" * 60)
				sys.exit(0)  # Exit so user restarts with fresh imports
			else:
				print(f"  ⚠️  {success_count} installed, {fail_count} failed")
				print()
				if missing_required:
					print("  Some required packages could not be installed.")
					print("  Please install them manually:")
					print()
					for pkg in missing_required:
						if not check_package_installed(pkg["import_name"]):
							print(f"     pip install {pkg['name']}")
					print()
					print("=" * 60)
					sys.exit(1)
		else:
			if missing_required:
				print()
				print("  ❌ Cannot continue without required packages.")
				print()
				print("  Install manually with:")
				for pkg in missing_required:
					print(f"     pip install {pkg['name']}")
				print()
				print("=" * 60)
				sys.exit(1)
			else:
				print()
				print("  Continuing without optional packages...")
				print()
	
	print("=" * 60)
	
	# Return True only if no required packages are missing
	return len(missing_required) == 0


# Run requirements check on import (but not if just checking syntax)
if __name__ == "__main__":
	pass  # Will run check in main()


try:
	from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except Exception:  # cryptography not installed
	AESGCM = None  # type: ignore

try:
	import psutil
except Exception:  # psutil not installed
	psutil = None  # type: ignore

try:
	from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
	from cryptography.hazmat.backends import default_backend
except Exception:
	Scrypt = None  # type: ignore

# Archive format: MAGIC (7) + salt (16) + nonce (12) + ciphertext
ARCHIVE_MAGIC = b"AURKA1\x00"
SALT_LEN = 16
NONCE_LEN = 12

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")


@dataclasses.dataclass
class BrowserConfig:
	name: str
	kind: str  # "chromium" | "firefox"
	win_base: Path
	linux_base: Path
	process_names: List[str]


BROWSERS: List[BrowserConfig] = [
	BrowserConfig(
		name="chrome",
		kind="chromium",
		win_base=Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/User Data",
		linux_base=Path.home() / ".config/google-chrome",
		process_names=["chrome.exe", "chrome"],
	),
	BrowserConfig(
		name="edge",
		kind="chromium",
		win_base=Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/User Data",
		linux_base=Path.home() / ".config/microsoft-edge",
		process_names=["msedge.exe", "microsoft-edge"],
	),
	BrowserConfig(
		name="brave",
		kind="chromium",
		win_base=Path(os.environ.get("LOCALAPPDATA", "")) / "BraveSoftware/Brave-Browser/User Data",
		linux_base=Path.home() / ".config/BraveSoftware/Brave-Browser",
		process_names=["brave.exe", "brave"],
	),
	BrowserConfig(
		name="firefox",
		kind="firefox",
		win_base=Path(os.environ.get("APPDATA", "")) / "Mozilla/Firefox/Profiles",
		linux_base=Path.home() / ".mozilla/firefox",
		process_names=["firefox.exe", "firefox"],
	),
]


def human_time() -> str:
	return time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())


# =============================================================================
# BROWSER VERSION DETECTION
# =============================================================================

def get_chromium_version(browser_base: Path) -> Optional[str]:
	"""Get the version of a Chromium-based browser from its Local State file.
	
	Returns version string like "120.0.6099.130" or None if not found.
	"""
	local_state = browser_base / "Local State"
	if not local_state.exists():
		return None
	
	try:
		data = json.loads(local_state.read_text(encoding="utf-8"))
		# Try different version locations
		version = data.get("browser", {}).get("last_whats_new_version")
		if not version:
			version = data.get("extensions", {}).get("last_chrome_version")
		if not version:
			# Try to get from any profile's Preferences
			for profile_dir in browser_base.iterdir():
				prefs_file = profile_dir / "Preferences"
				if prefs_file.exists():
					try:
						prefs = json.loads(prefs_file.read_text(encoding="utf-8"))
						version = prefs.get("extensions", {}).get("last_chrome_version")
						if version:
							break
					except:
						continue
		return version
	except (json.JSONDecodeError, IOError, PermissionError):
		return None


def get_firefox_version(browser_base: Path) -> Optional[str]:
	"""Get the version of Firefox from compatibility.ini in a profile.
	
	Returns version string like "120.0" or None if not found.
	"""
	# Check profiles for compatibility.ini
	try:
		for profile_dir in browser_base.iterdir():
			if profile_dir.is_dir():
				compat_file = profile_dir / "compatibility.ini"
				if compat_file.exists():
					content = compat_file.read_text(encoding="utf-8")
					for line in content.splitlines():
						if line.startswith("LastVersion="):
							# Format: LastVersion=120.0_20231127123456
							version = line.split("=")[1].split("_")[0]
							return version
	except (IOError, PermissionError):
		pass
	return None


def get_browser_version(browser: "BrowserConfig") -> Optional[str]:
	"""Get the version of a browser."""
	base = browser.win_base if WINDOWS else browser.linux_base
	if not base.exists():
		return None
	
	if browser.kind == "chromium":
		return get_chromium_version(base)
	elif browser.kind == "firefox":
		return get_firefox_version(base)
	return None


def get_chromium_major_version(version_str: Optional[str]) -> int:
	"""Extract major version number from version string.
	
	Returns major version (e.g., 120 from "120.0.6099.130") or 0 if unknown.
	"""
	if not version_str:
		return 0
	try:
		return int(version_str.split(".")[0])
	except (ValueError, IndexError):
		return 0


def get_cookies_db_path(profile_path: Path, browser_version: Optional[str] = None) -> Path:
	"""Get the correct path to the Cookies database based on browser version.
	
	Chromium 96+ moved cookies to Network/Cookies subfolder.
	"""
	major_version = get_chromium_major_version(browser_version)
	
	# New location (Chromium 96+): Network/Cookies
	new_location = profile_path / "Network" / "Cookies"
	# Legacy location: Cookies
	legacy_location = profile_path / "Cookies"
	
	# If we know the version, use it to determine location
	if major_version >= 96:
		if new_location.exists():
			return new_location
	
	# Otherwise check which one exists
	if new_location.exists():
		return new_location
	if legacy_location.exists():
		return legacy_location
	
	# Default to new location for creation
	return new_location


def get_login_data_path(profile_path: Path) -> Path:
	"""Get the path to the Login Data database.
	
	Login Data is still in the profile root (not moved to Network/).
	"""
	return profile_path / "Login Data"


def check_browser_compatibility(source_version: Optional[str], dest_version: Optional[str]) -> Dict:
	"""Check compatibility between source and destination browser versions.
	
	Returns a dict with:
	- compatible: bool - whether migration should work
	- warnings: List[str] - any warnings to show user
	- info: str - human-readable version info
	"""
	result = {
		"compatible": True,
		"warnings": [],
		"info": "",
	}
	
	src_major = get_chromium_major_version(source_version)
	dst_major = get_chromium_major_version(dest_version)
	
	# Build info string
	if source_version and dest_version:
		result["info"] = f"Source: v{source_version} → Destination: v{dest_version}"
	elif source_version:
		result["info"] = f"Source: v{source_version}"
	elif dest_version:
		result["info"] = f"Destination: v{dest_version}"
	else:
		result["info"] = "Version unknown"
	
	# Check for potential issues
	if src_major > 0 and dst_major > 0:
		version_diff = abs(src_major - dst_major)
		
		if version_diff > 20:
			result["warnings"].append(
				f"Large version gap ({version_diff} versions) - some data may not migrate correctly"
			)
		
		if src_major >= 96 and dst_major < 96:
			result["warnings"].append(
				"Source uses new cookie location, destination uses legacy - will attempt conversion"
			)
		elif src_major < 96 and dst_major >= 96:
			result["warnings"].append(
				"Source uses legacy cookie location, destination uses new - will attempt conversion"
			)
	
	# Still compatible, just with warnings
	return result


def show_browser_versions(browsers_with_profiles: List[tuple]) -> None:
	"""Display detected browser versions to the user."""
	print()
	print("  📋 Detected Browser Versions:")
	print()
	for browser, profiles, size_mb in browsers_with_profiles:
		version = get_browser_version(browser)
		version_str = f"v{version}" if version else "unknown version"
		print(f"     {browser.name.capitalize():10} - {version_str}")
	print()


def clear_screen() -> None:
	"""Clear the terminal screen."""
	os.system("cls" if WINDOWS else "clear")


def get_browser_size(browser: "BrowserConfig", profiles: List[Path]) -> float:
	"""Calculate total size of browser profiles in MB."""
	total = 0
	for p in profiles:
		try:
			total += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
		except (OSError, PermissionError):
			pass
	return total / (1024 * 1024)


def interactive_browser_selection(browsers_with_profiles: List[tuple]) -> List[str]:
	"""Show interactive menu for browser selection. Returns list of selected browser names."""
	if not browsers_with_profiles:
		return []
	
	print("\n" + "=" * 60)
	print("       🌐 AURKA - Browser Selection")
	print("=" * 60)
	print()
	
	for i, (browser, profiles, size_mb) in enumerate(browsers_with_profiles, 1):
		profile_text = "profile" if len(profiles) == 1 else "profiles"
		version = get_browser_version(browser)
		version_str = f"v{version}" if version else ""
		print(f"  [{i}] {browser.name.capitalize():10} - {len(profiles)} {profile_text} ({size_mb:.1f} MB) {version_str}")
	
	print()
	print("-" * 60)
	print("  [A] Select ALL browsers")
	print("  [Q] Quit / Cancel")
	print("-" * 60)
	print()
	
	while True:
		choice = input("Enter your choice (e.g., 1,3 or A for all): ").strip().upper()
		
		if choice == "Q":
			return []
		
		if choice == "A":
			return [b.name for b, _, _ in browsers_with_profiles]
		
		# Parse comma-separated numbers
		try:
			indices = [int(x.strip()) for x in choice.split(",")]
			selected = []
			valid = True
			for idx in indices:
				if 1 <= idx <= len(browsers_with_profiles):
					selected.append(browsers_with_profiles[idx - 1][0].name)
				else:
					print(f"  ❌ Invalid option: {idx}")
					valid = False
					break
			if valid and selected:
				return selected
		except ValueError:
			print("  ❌ Please enter numbers separated by commas, 'A' for all, or 'Q' to quit.")


def interactive_profile_selection(browser_name: str, profiles: List[Path]) -> List[Path]:
	"""Show interactive menu for profile selection within a browser. Returns list of selected profile paths."""
	if not profiles:
		return []
	
	if len(profiles) == 1:
		# Only one profile, auto-select
		return profiles
	
	print()
	print(f"  📁 {browser_name.capitalize()} Profiles:")
	print()
	
	for i, p in enumerate(profiles, 1):
		try:
			size_mb = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 * 1024)
		except (OSError, PermissionError):
			size_mb = 0
		print(f"    [{i}] {p.name} ({size_mb:.1f} MB)")
	
	print()
	print(f"    [A] Select ALL profiles")
	print()
	
	while True:
		choice = input(f"  Select profiles for {browser_name} (e.g., 1,2 or A): ").strip().upper()
		
		if choice == "A":
			return profiles
		
		try:
			indices = [int(x.strip()) for x in choice.split(",")]
			selected = []
			valid = True
			for idx in indices:
				if 1 <= idx <= len(profiles):
					selected.append(profiles[idx - 1])
				else:
					print(f"    ❌ Invalid option: {idx}")
					valid = False
					break
			if valid and selected:
				return selected
		except ValueError:
			print("    ❌ Please enter numbers separated by commas or 'A' for all.")


def interactive_import_selection(manifest: Dict) -> List[tuple]:
	"""Show interactive menu for selecting what to import from archive. Returns list of (browser_name, profile_names)."""
	browsers = manifest.get("browsers", [])
	if not browsers:
		return []
	
	print("\n" + "=" * 60)
	print("       📥 AURKA - Import Selection")
	print("=" * 60)
	print()
	print("  The archive contains:")
	print()
	
	browser_data = []
	for i, b in enumerate(browsers, 1):
		name = b["name"]
		profiles = b.get("profiles", [])
		profile_text = "profile" if len(profiles) == 1 else "profiles"
		print(f"  [{i}] {name.capitalize():10} - {len(profiles)} {profile_text}")
		for pname in profiles:
			print(f"        • {pname}")
		browser_data.append((name, profiles))
	
	print()
	print("-" * 60)
	print("  [A] Import ALL")
	print("  [Q] Quit / Cancel")
	print("-" * 60)
	print()
	
	while True:
		choice = input("Select browsers to import (e.g., 1,2 or A for all): ").strip().upper()
		
		if choice == "Q":
			return []
		
		if choice == "A":
			return browser_data
		
		try:
			indices = [int(x.strip()) for x in choice.split(",")]
			selected = []
			valid = True
			for idx in indices:
				if 1 <= idx <= len(browser_data):
					selected.append(browser_data[idx - 1])
				else:
					print(f"  ❌ Invalid option: {idx}")
					valid = False
					break
			if valid and selected:
				return selected
		except ValueError:
			print("  ❌ Please enter numbers separated by commas, 'A' for all, or 'Q' to quit.")


def ensure_dir(path: Path) -> None:
	path.mkdir(parents=True, exist_ok=True)


def set_restrictive_permissions(path: Path) -> None:
	"""Set restrictive permissions (700 for dirs, 600 for files) on Linux/macOS."""
	if WINDOWS:
		return
	try:
		if path.is_dir():
			path.chmod(stat.S_IRWXU)
			for child in path.rglob("*"):
				if child.is_dir():
					child.chmod(stat.S_IRWXU)
				else:
					child.chmod(stat.S_IRUSR | stat.S_IWUSR)
		else:
			path.chmod(stat.S_IRUSR | stat.S_IWUSR)
	except OSError as e:
		log.warning(f"Could not set permissions on {path}: {e}")


def parse_firefox_profiles(base: Path) -> List[Path]:
	"""Parse Firefox profiles.ini to find actual profile directories."""
	profiles_ini = base.parent / "profiles.ini"
	if not profiles_ini.exists():
		# Fallback: return subdirs that look like profiles
		return [p for p in base.iterdir() if p.is_dir() and "." in p.name]
	config = configparser.ConfigParser()
	config.read(profiles_ini, encoding="utf-8")
	profiles = []
	for section in config.sections():
		if section.startswith("Profile"):
			path_val = config.get(section, "Path", fallback=None)
			is_relative = config.getint(section, "IsRelative", fallback=1)
			if path_val:
				if is_relative:
					profile_path = base.parent / path_val
				else:
					profile_path = Path(path_val)
				if profile_path.exists():
					profiles.append(profile_path)
	return profiles


def derive_key_scrypt(passphrase: str, salt: bytes) -> bytes:
	"""Derive a 32-byte key using scrypt."""
	if Scrypt is None:
		# Fallback to SHA-256 if scrypt unavailable
		return hashlib.sha256(salt + passphrase.encode("utf-8")).digest()
	kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1, backend=default_backend())
	return kdf.derive(passphrase.encode("utf-8"))


def dpapi_decrypt(blob: bytes) -> bytes:
	if not WINDOWS:
		raise RuntimeError("DPAPI decrypt only works on Windows exports")
	import ctypes
	import ctypes.wintypes as wt

	class DATA_BLOB(ctypes.Structure):
		_fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

	in_blob = DATA_BLOB(len(blob), ctypes.cast(ctypes.create_string_buffer(blob), ctypes.POINTER(ctypes.c_char)))
	out_blob = DATA_BLOB()
	if ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)) == 0:
		raise RuntimeError("DPAPI decrypt failed")
	try:
		return ctypes.string_at(out_blob.pbData, out_blob.cbData)
	finally:
		ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def load_chromium_key(profile_root: Path) -> Optional[bytes]:
	local_state = profile_root.parent / "Local State"
	if not local_state.exists():
		return None
	data = json.loads(local_state.read_text(encoding="utf-8"))
	enc_key_b64 = data.get("os_crypt", {}).get("encrypted_key")
	if not enc_key_b64:
		return None
	enc = base64.b64decode(enc_key_b64)
	if enc.startswith(b"DPAPI"):
		enc = enc[len(b"DPAPI") :]
	return dpapi_decrypt(enc)


def decrypt_chromium_value(raw: bytes, key: bytes) -> bytes:
	# Check for v20 App-Bound encryption first (cannot decrypt without elevated privileges)
	if raw[:3] == b"v20":
		raise ValueError("v20 App-Bound encryption - cannot decrypt")
	
	# AES-GCM payload: v10|v11 + 12-byte nonce + ciphertext|tag
	prefix = raw[:3]
	if prefix not in (b"v10", b"v11"):
		return dpapi_decrypt(raw)
	nonce = raw[3:15]
	cipher = raw[15:]
	aesgcm = AESGCM(key)
	return aesgcm.decrypt(nonce, cipher, None)


def get_linux_chromium_key(browser_name: str = "Chromium") -> bytes:
	"""Get or derive the encryption key for Chromium on Linux.
	
	Linux Chromium uses:
	- GNOME Keyring or KWallet if available (stores 'Chrome Safe Storage' key)
	- Falls back to hardcoded password 'peanuts' with PBKDF2
	
	We try to get the real key from the keyring first, then fall back to 'peanuts'.
	"""
	import hashlib
	
	# Map browser names to their keyring entry names
	keyring_names = {
		"chrome": "Chrome Safe Storage",
		"google chrome": "Chrome Safe Storage", 
		"chromium": "Chromium Safe Storage",
		"brave": "Brave Safe Storage",
		"brave-browser": "Brave Safe Storage",
		"bravesoftware": "Brave Safe Storage",
		"edge": "Edge Safe Storage",
		"microsoft edge": "Edge Safe Storage",
		"msedge": "Edge Safe Storage",
		"opera": "Opera Safe Storage",
		"vivaldi": "Vivaldi Safe Storage",
	}
	
	# Normalize browser name
	browser_lower = browser_name.lower().replace("-", "").replace("_", "")
	keyring_key_name = None
	for key, value in keyring_names.items():
		if key.replace("-", "").replace("_", "") in browser_lower or browser_lower in key.replace("-", "").replace("_", ""):
			keyring_key_name = value
			break
	
	if not keyring_key_name:
		keyring_key_name = "Chrome Safe Storage"  # Default
	
	# Try to get key from Secret Service (GNOME Keyring, KDE Wallet, etc.)
	password = None
	try:
		import secretstorage
		bus = secretstorage.dbus_init()
		collection = secretstorage.get_default_collection(bus)
		
		if collection.is_locked():
			collection.unlock()
		
		# Search for the browser's safe storage entry
		for item in collection.get_all_items():
			if item.get_label() == keyring_key_name:
				password = item.get_secret()
				log.debug(f"Found encryption key in keyring: {keyring_key_name}")
				break
		
		if password is None:
			log.debug(f"Key '{keyring_key_name}' not found in keyring, trying fallback...")
	except ImportError:
		log.debug("secretstorage not available, using fallback key")
	except Exception as e:
		log.debug(f"Could not access keyring: {e}, using fallback key")
	
	# Fallback to hardcoded password if keyring access failed
	if password is None:
		password = b"peanuts"
	elif isinstance(password, str):
		password = password.encode("utf-8")
	
	# Salt used by Chromium
	salt = b"saltysalt"
	# PBKDF2 with 1 iteration, 16 byte key
	key = hashlib.pbkdf2_hmac("sha1", password, salt, 1, dklen=16)
	return key


# Cache for browser name used in encryption
_current_browser_for_encryption = "Chromium"


def set_encryption_browser(browser_name: str):
	"""Set the browser name to use for encryption key derivation."""
	global _current_browser_for_encryption
	_current_browser_for_encryption = browser_name


def encrypt_chromium_value_linux(plaintext: str) -> bytes:
	"""Encrypt a value for Chromium on Linux using v11 format (AES-GCM).
	
	Linux Chromium v11 format: b'v11' + nonce(12) + ciphertext + tag(16)
	Uses AES-128-GCM for authenticated encryption.
	"""
	try:
		from cryptography.hazmat.primitives.ciphers.aead import AESGCM
		import os as _os
	except ImportError:
		log.warning("cryptography not available, cannot encrypt cookies")
		return plaintext.encode("utf-8")
	
	key = get_linux_chromium_key(_current_browser_for_encryption)
	
	# Generate random 12-byte nonce for GCM
	nonce = _os.urandom(12)
	
	# Encrypt with AES-GCM
	aesgcm = AESGCM(key)
	ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
	
	# Format: v11 + nonce + ciphertext (includes auth tag)
	return b"v11" + nonce + ciphertext


def encrypt_chromium_value_linux_v10(plaintext: str) -> bytes:
	"""Encrypt a value for Chromium on Linux using v10 format (AES-128-CBC).
	
	Legacy v10 format: b'v10' + ciphertext
	Uses AES-128-CBC with PKCS7 padding and fixed IV of 16 spaces.
	"""
	try:
		from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
		from cryptography.hazmat.primitives import padding
		from cryptography.hazmat.backends import default_backend
	except ImportError:
		log.warning("cryptography not available, cannot encrypt cookies")
		return plaintext.encode("utf-8")
	
	key = get_linux_chromium_key(_current_browser_for_encryption)
	# Chromium uses a fixed IV of 16 spaces for v10
	iv = b" " * 16
	
	# Pad the plaintext using PKCS7
	padder = padding.PKCS7(128).padder()
	padded_data = padder.update(plaintext.encode("utf-8")) + padder.finalize()
	
	# Encrypt with AES-128-CBC
	cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
	encryptor = cipher.encryptor()
	ciphertext = encryptor.update(padded_data) + encryptor.finalize()
	
	# Format: v10 + ciphertext (IV is fixed so not included)
	return b"v10" + ciphertext


def decrypt_chromium_value_linux(raw: bytes) -> str:
	"""Decrypt a v10 or v11 encrypted value on Linux."""
	try:
		from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
		from cryptography.hazmat.primitives import padding
		from cryptography.hazmat.primitives.ciphers.aead import AESGCM
		from cryptography.hazmat.backends import default_backend
	except ImportError:
		return raw.decode("utf-8", errors="ignore")
	
	key = get_linux_chromium_key(_current_browser_for_encryption)
	
	# v11 format: AES-GCM
	if raw.startswith(b"v11"):
		nonce = raw[3:15]
		ciphertext = raw[15:]
		aesgcm = AESGCM(key)
		try:
			plaintext = aesgcm.decrypt(nonce, ciphertext, None)
			return plaintext.decode("utf-8", errors="ignore")
		except Exception:
			return raw.decode("utf-8", errors="ignore")
	
	# v10 format: AES-CBC
	if raw.startswith(b"v10"):
		iv = b" " * 16
		ciphertext = raw[3:]
		cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
		decryptor = cipher.decryptor()
		padded_data = decryptor.update(ciphertext) + decryptor.finalize()
		unpadder = padding.PKCS7(128).unpadder()
		try:
			data = unpadder.update(padded_data) + unpadder.finalize()
			return data.decode("utf-8", errors="ignore")
		except Exception:
			return raw.decode("utf-8", errors="ignore")
	
	return raw.decode("utf-8", errors="ignore")


def import_cookies_from_extension_json(json_path: Path, browser_profile: Path, filter_domains: Optional[List[str]] = None) -> int:
	"""Import cookies from Cookie-Editor extension JSON format into a browser's database.
	
	Cookie-Editor format:
	{
		"domain": ".google.com",
		"expirationDate": 1780934665.770513,
		"hostOnly": false,
		"httpOnly": true,
		"name": "SID",
		"path": "/",
		"sameSite": "lax",
		"secure": true,
		"session": false,
		"value": "..."
	}
	
	Args:
		json_path: Path to the Cookie-Editor JSON file
		browser_profile: Path to the browser profile directory
		filter_domains: Optional list of domain patterns to include (e.g., ['google.com', 'youtube.com'])
	
	Returns the number of cookies imported.
	"""
	if not json_path.exists():
		log.error(f"Cookie file not found: {json_path}")
		return 0
	
	try:
		cookies = json.loads(json_path.read_text(encoding="utf-8"))
	except (json.JSONDecodeError, IOError) as e:
		log.error(f"Failed to read cookies JSON: {e}")
		return 0
	
	if not cookies:
		log.warning("No cookies found in JSON file")
		return 0
	
	log.info(f"Found {len(cookies)} cookies in JSON file")
	
	# Check for cookies database location (newer Chrome uses Network subfolder)
	cookies_db = browser_profile / "Network" / "Cookies"
	if not cookies_db.exists():
		cookies_db = browser_profile / "Cookies"
	
	if not cookies_db.exists():
		# Create a new Cookies database
		log.info("Creating new cookies database...")
		cookies_db = browser_profile / "Network" / "Cookies"
		cookies_db.parent.mkdir(parents=True, exist_ok=True)
		try:
			with sqlite3.connect(cookies_db) as conn:
				conn.execute("""
					CREATE TABLE IF NOT EXISTS cookies (
						creation_utc INTEGER NOT NULL,
						host_key TEXT NOT NULL,
						top_frame_site_key TEXT NOT NULL DEFAULT '',
						name TEXT NOT NULL,
						value TEXT NOT NULL,
						encrypted_value BLOB NOT NULL DEFAULT '',
						path TEXT NOT NULL,
						expires_utc INTEGER NOT NULL,
						is_secure INTEGER NOT NULL,
						is_httponly INTEGER NOT NULL,
						last_access_utc INTEGER NOT NULL,
						has_expires INTEGER NOT NULL DEFAULT 1,
						is_persistent INTEGER NOT NULL DEFAULT 1,
						priority INTEGER NOT NULL DEFAULT 1,
						samesite INTEGER NOT NULL DEFAULT -1,
						source_scheme INTEGER NOT NULL DEFAULT 0,
						source_port INTEGER NOT NULL DEFAULT -1,
						last_update_utc INTEGER NOT NULL DEFAULT 0,
						source_type INTEGER NOT NULL DEFAULT 0,
						has_cross_site_ancestor INTEGER NOT NULL DEFAULT 0,
						UNIQUE (host_key, top_frame_site_key, name, path, source_scheme, source_port)
					)
				""")
				conn.execute("CREATE INDEX IF NOT EXISTS cookies_domain ON cookies(host_key)")
				conn.commit()
		except Exception as e:
			log.error(f"Failed to create cookies database: {e}")
			return 0
	
	# Make backup
	backup_path = cookies_db.with_suffix(".db.bak")
	if cookies_db.exists():
		shutil.copy2(cookies_db, backup_path)
		log.info(f"Backed up existing cookies to {backup_path}")
	
	imported = 0
	skipped = 0
	
	try:
		with sqlite3.connect(cookies_db) as conn:
			cursor = conn.cursor()
			
			for cookie in cookies:
				try:
					# Cookie-Editor format fields
					domain = cookie.get("domain", "")
					name = cookie.get("name", "")
					value = cookie.get("value", "")
					path = cookie.get("path", "/")
					expiration = cookie.get("expirationDate", 0)
					secure = 1 if cookie.get("secure", False) else 0
					httponly = 1 if cookie.get("httpOnly", False) else 0
					session = cookie.get("session", False)
					samesite_str = cookie.get("sameSite", "")
					
					# Skip if no domain or name
					if not domain or not name:
						continue
					
					# Filter by domain if specified
					if filter_domains:
						matched = False
						for fd in filter_domains:
							if fd.lower() in domain.lower():
								matched = True
								break
						if not matched:
							skipped += 1
							continue
					
					# Convert domain to host_key format (Chromium uses leading dot for domain cookies)
					host_key = domain
					if not host_key.startswith(".") and not cookie.get("hostOnly", True):
						host_key = "." + host_key
					
					# Convert expiration time
					# Cookie-Editor uses Unix timestamp (seconds), Chromium uses microseconds since Jan 1, 1601
					if expiration:
						# Convert from Unix seconds to Chrome epoch (microseconds since 1601)
						expires_utc = int(expiration * 1000000) + 11644473600000000
					else:
						# Session cookie or no expiration
						expires_utc = 0
					
					# Map sameSite string to integer
					samesite_map = {"no_restriction": 0, "lax": 1, "strict": 2, None: -1, "": -1}
					samesite = samesite_map.get(samesite_str.lower() if samesite_str else "", -1)
					
					# Current timestamp for creation
					creation_utc = int(time.time() * 1000000) + 11644473600000000
					
					# Check if cookie already exists
					cursor.execute(
						"SELECT COUNT(*) FROM cookies WHERE host_key = ? AND name = ? AND path = ?",
						(host_key, name, path)
					)
					exists = cursor.fetchone()[0] > 0
					
					if exists:
						# Update existing cookie
						cursor.execute(
							"""UPDATE cookies 
							   SET value = ?, encrypted_value = '', expires_utc = ?, 
							       is_secure = ?, is_httponly = ?, samesite = ?, 
							       last_access_utc = ?, last_update_utc = ?
							   WHERE host_key = ? AND name = ? AND path = ?""",
							(value, expires_utc, secure, httponly, samesite, 
							 creation_utc, creation_utc, host_key, name, path)
						)
					else:
						# Insert new cookie
						cursor.execute(
							"""INSERT INTO cookies 
							   (creation_utc, host_key, top_frame_site_key, name, value, 
							    encrypted_value, path, expires_utc, is_secure, is_httponly,
							    last_access_utc, has_expires, is_persistent, priority, 
							    samesite, source_scheme, source_port, last_update_utc)
							   VALUES (?, ?, '', ?, ?, '', ?, ?, ?, ?, ?, ?, ?, 1, ?, 2, -1, ?)""",
							(creation_utc, host_key, name, value, path, expires_utc,
							 secure, httponly, creation_utc, 
							 1 if expires_utc > 0 else 0,  # has_expires
							 1 if not session else 0,  # is_persistent
							 samesite, creation_utc)
						)
					imported += 1
					
				except Exception as e:
					log.debug(f"Failed to import cookie {cookie.get('name', '?')}@{cookie.get('domain', '?')}: {e}")
					continue
			
			conn.commit()
		
		if filter_domains:
			log.info(f"✅ Imported {imported} cookies (skipped {skipped} not matching filter)")
		else:
			log.info(f"✅ Imported {imported} cookies")
		return imported
		
	except Exception as e:
		log.error(f"Failed to import cookies: {e}")
		if backup_path and backup_path.exists():
			shutil.copy2(backup_path, cookies_db)
			log.info("Restored cookies database from backup")
		return 0


def import_cookies_to_linux_browser(cookies_json_path: Path, browser_profile: Path) -> int:
	"""Import cookies from JSON into a Linux Chromium browser's database.
	
	Returns the number of cookies imported.
	"""
	if not cookies_json_path.exists():
		log.debug(f"No cookies file at {cookies_json_path}")
		return 0
	
	# Check both old and new cookie locations (newer Chrome moved to Network subfolder)
	cookies_db = browser_profile / "Network" / "Cookies"
	if not cookies_db.exists():
		cookies_db = browser_profile / "Cookies"
	
	if not cookies_db.exists():
		# Create a new Cookies database if it doesn't exist
		log.info("Creating new cookies database...")
		cookies_db = browser_profile / "Network" / "Cookies"
		cookies_db.parent.mkdir(parents=True, exist_ok=True)
		# Create the cookies table
		try:
			with sqlite3.connect(cookies_db) as conn:
				conn.execute("""
					CREATE TABLE IF NOT EXISTS cookies (
						creation_utc INTEGER NOT NULL,
						host_key TEXT NOT NULL,
						top_frame_site_key TEXT NOT NULL DEFAULT '',
						name TEXT NOT NULL,
						value TEXT NOT NULL,
						encrypted_value BLOB NOT NULL DEFAULT '',
						path TEXT NOT NULL,
						expires_utc INTEGER NOT NULL,
						is_secure INTEGER NOT NULL,
						is_httponly INTEGER NOT NULL,
						last_access_utc INTEGER NOT NULL,
						has_expires INTEGER NOT NULL DEFAULT 1,
						is_persistent INTEGER NOT NULL DEFAULT 1,
						priority INTEGER NOT NULL DEFAULT 1,
						samesite INTEGER NOT NULL DEFAULT -1,
						source_scheme INTEGER NOT NULL DEFAULT 0,
						source_port INTEGER NOT NULL DEFAULT -1,
						last_update_utc INTEGER NOT NULL DEFAULT 0,
						source_type INTEGER NOT NULL DEFAULT 0,
						has_cross_site_ancestor INTEGER NOT NULL DEFAULT 0,
						UNIQUE (host_key, top_frame_site_key, name, path, source_scheme, source_port)
					)
				""")
				conn.execute("CREATE INDEX IF NOT EXISTS cookies_domain ON cookies(host_key)")
				conn.commit()
		except Exception as e:
			log.error(f"Failed to create cookies database: {e}")
			return 0
	
	try:
		cookies = json.loads(cookies_json_path.read_text(encoding="utf-8"))
	except (json.JSONDecodeError, IOError) as e:
		log.warning(f"Failed to read cookies JSON: {e}")
		return 0
	
	if not cookies:
		return 0
	
	imported = 0
	backup_path = None
	try:
		# Make a backup of the original cookies database if it exists
		if cookies_db.exists():
			backup_path = cookies_db.with_suffix(".db.bak")
			shutil.copy2(cookies_db, backup_path)
		
		with sqlite3.connect(cookies_db) as conn:
			cursor = conn.cursor()
			
			for cookie in cookies:
				try:
					host = cookie.get("host", "")
					name = cookie.get("name", "")
					value = cookie.get("value", "")
					path = cookie.get("path", "/")
					expires = cookie.get("expires_utc", 0)
					secure = 1 if cookie.get("secure", False) else 0
					httponly = 1 if cookie.get("httponly", False) else 0
					
					# Skip empty cookies
					if not host or not name:
						continue
					
					# Store cookie value unencrypted - let browser encrypt on next write
					# This avoids encryption key mismatches
					
					# Check if cookie already exists
					cursor.execute(
						"SELECT COUNT(*) FROM cookies WHERE host_key = ? AND name = ? AND path = ?",
						(host, name, path)
					)
					exists = cursor.fetchone()[0] > 0
					
					if exists:
						# Update existing cookie - store in value field, clear encrypted_value
						cursor.execute(
							"""UPDATE cookies 
							   SET value = ?, encrypted_value = '', expires_utc = ?, is_secure = ?, is_httponly = ?
							   WHERE host_key = ? AND name = ? AND path = ?""",
							(value, expires, secure, httponly, host, name, path)
						)
					else:
						# Insert new cookie with unencrypted value
						# Get current timestamp for creation
						creation_utc = int(time.time() * 1000000) + 11644473600000000  # Chrome epoch
						cursor.execute(
							"""INSERT OR REPLACE INTO cookies 
							   (host_key, name, value, encrypted_value, path, expires_utc, 
							    is_secure, is_httponly, creation_utc, last_access_utc,
							    has_expires, is_persistent, priority, samesite, source_scheme)
							   VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, 1, 1, 1, 0, 2)""",
							(host, name, value, path, expires, secure, httponly,
							 creation_utc, creation_utc)
						)
					imported += 1
				except Exception as e:
					log.debug(f"Failed to import cookie {cookie.get('name', '?')}: {e}")
					continue
			
			conn.commit()
		
		log.info(f"Imported {imported} cookies into browser database")
		return imported
		
	except Exception as e:
		log.error(f"Failed to import cookies: {e}")
		# Try to restore backup
		if backup_path and backup_path.exists():
			shutil.copy2(backup_path, cookies_db)
			log.info("Restored cookies database from backup")
		return 0


def import_passwords_to_linux_browser(passwords_json_path: Path, browser_profile: Path) -> int:
	"""Import passwords from JSON into a Linux Chromium browser's Login Data database.
	
	Returns the number of passwords imported.
	"""
	if not passwords_json_path.exists():
		log.debug(f"No passwords file at {passwords_json_path}")
		return 0
	
	logins_db = browser_profile / "Login Data"
	if not logins_db.exists():
		# Create a new Login Data database if it doesn't exist
		log.info("Creating new logins database...")
		try:
			with sqlite3.connect(logins_db) as conn:
				conn.execute("""
					CREATE TABLE IF NOT EXISTS logins (
						origin_url TEXT NOT NULL,
						action_url TEXT,
						username_element TEXT,
						username_value TEXT,
						password_element TEXT,
						password_value BLOB,
						submit_element TEXT,
						signon_realm TEXT NOT NULL,
						date_created INTEGER NOT NULL,
						blacklisted_by_user INTEGER NOT NULL DEFAULT 0,
						scheme INTEGER NOT NULL DEFAULT 0,
						password_type INTEGER DEFAULT 0,
						times_used INTEGER DEFAULT 0,
						form_data BLOB,
						display_name TEXT,
						icon_url TEXT,
						federation_url TEXT,
						skip_zero_click INTEGER DEFAULT 0,
						generation_upload_status INTEGER DEFAULT 0,
						possible_username_pairs BLOB,
						id INTEGER PRIMARY KEY AUTOINCREMENT,
						date_last_used INTEGER DEFAULT 0,
						moving_blocked_for BLOB,
						date_password_modified INTEGER DEFAULT 0,
						sender_email TEXT,
						sender_name TEXT,
						date_received INTEGER,
						sharing_notification_displayed INTEGER DEFAULT 0,
						keychain_identifier BLOB,
						sender_profile_image_url TEXT
					)
				""")
				conn.execute("CREATE INDEX IF NOT EXISTS logins_signon ON logins(signon_realm)")
				conn.commit()
		except Exception as e:
			log.error(f"Failed to create logins database: {e}")
			return 0
	
	try:
		passwords = json.loads(passwords_json_path.read_text(encoding="utf-8"))
	except (json.JSONDecodeError, IOError) as e:
		log.warning(f"Failed to read passwords JSON: {e}")
		return 0
	
	if not passwords:
		return 0
	
	imported = 0
	try:
		# Make a backup of the original logins database
		backup_path = logins_db.with_suffix(".db.bak")
		if logins_db.exists():
			shutil.copy2(logins_db, backup_path)
		
		with sqlite3.connect(logins_db) as conn:
			cursor = conn.cursor()
			
			for entry in passwords:
				try:
					origin = entry.get("origin", "")
					username = entry.get("username", "")
					password = entry.get("password", "")
					
					# Skip empty entries
					if not origin or not password:
						continue
					
					# Encrypt the password for Linux Chromium
					encrypted_password = encrypt_chromium_value_linux(password)
					
					# Get current timestamp
					creation_time = int(time.time() * 1000000) + 11644473600000000  # Chrome epoch
					
					# Check if login already exists
					cursor.execute(
						"SELECT COUNT(*) FROM logins WHERE origin_url = ? AND username_value = ?",
						(origin, username)
					)
					exists = cursor.fetchone()[0] > 0
					
					if exists:
						# Update existing login
						cursor.execute(
							"""UPDATE logins 
							   SET password_value = ?
							   WHERE origin_url = ? AND username_value = ?""",
							(encrypted_password, origin, username)
						)
					else:
						# Insert new login
						# action_url is typically the same as origin for form-based logins
						action_url = origin
						cursor.execute(
							"""INSERT INTO logins 
							   (origin_url, action_url, username_element, username_value, 
							    password_element, password_value, signon_realm, 
							    date_created, blacklisted_by_user, scheme, password_type,
							    times_used, date_last_used, date_password_modified)
							   VALUES (?, ?, '', ?, '', ?, ?, ?, 0, 0, 0, 1, ?, ?)""",
							(origin, action_url, username, encrypted_password, origin,
							 creation_time, creation_time, creation_time)
						)
					imported += 1
				except Exception as e:
					log.debug(f"Failed to import password for {entry.get('origin', '?')}: {e}")
					continue
			
			conn.commit()
		
		log.info(f"Imported {imported} passwords into browser database")
		return imported
		
	except Exception as e:
		log.error(f"Failed to import passwords: {e}")
		# Try to restore backup
		if backup_path and backup_path.exists():
			shutil.copy2(backup_path, logins_db)
			log.info("Restored logins database from backup")
		return 0


def export_cookies_via_cdp(browser_exe: Path, profile_dir: Path, out_file: Path) -> bool:
	"""Export cookies using Chrome DevTools Protocol.
	
	This bypasses v20 App-Bound encryption by asking the browser itself
	to provide the decrypted cookies.
	
	Returns True if successful.
	"""
	import subprocess
	import socket
	import urllib.request
	import urllib.error
	
	# Find an available port
	def find_free_port():
		with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
			s.bind(('127.0.0.1', 0))
			return s.getsockname()[1]
	
	port = find_free_port()
	
	# Create a temporary user data directory to avoid conflicts
	temp_profile = tempfile.mkdtemp(prefix="aurka_cdp_")
	
	try:
		# Copy the profile to temp location
		log.info("Preparing profile for cookie export...")
		temp_profile_path = Path(temp_profile) / "Default"
		shutil.copytree(profile_dir, temp_profile_path, dirs_exist_ok=True)
		
		# Launch browser with remote debugging
		log.info(f"Starting browser with remote debugging on port {port}...")
		proc = subprocess.Popen(
			[
				str(browser_exe),
				f"--user-data-dir={temp_profile}",
				f"--remote-debugging-port={port}",
				"--headless=new",
				"--disable-gpu",
				"--no-sandbox",
				"--disable-extensions",
			],
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
		)
		
		# Wait for browser to start
		time.sleep(3)
		
		# Get WebSocket URL from CDP
		try:
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as resp:
				version_info = json.loads(resp.read().decode())
				ws_url = version_info.get("webSocketDebuggerUrl", "")
		except urllib.error.URLError as e:
			log.error(f"Failed to connect to browser: {e}")
			proc.terminate()
			return False
		
		if not ws_url:
			log.error("Could not get WebSocket URL from browser")
			proc.terminate()
			return False
		
		# Use simple HTTP interface to get cookies (no websocket library needed)
		log.info("Fetching cookies from browser...")
		try:
			# Create a new page/target
			with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/new?about:blank", timeout=5) as resp:
				target_info = json.loads(resp.read().decode())
				target_id = target_info.get("id", "")
		except Exception as e:
			log.warning(f"Could not create target: {e}")
			target_id = None
		
		# Unfortunately, getting cookies via CDP requires WebSocket
		# Let's try an alternative: directly read from browser's cookie store while it's running
		# Actually, let's just terminate and inform user of the limitation
		
		proc.terminate()
		proc.wait(timeout=5)
		
		log.warning("CDP cookie export requires additional dependencies (websocket-client)")
		log.warning("Consider using browser extension export instead")
		return False
		
	except Exception as e:
		log.error(f"CDP export failed: {e}")
		return False
	finally:
		# Cleanup
		try:
			proc.terminate()
		except:
			pass
		try:
			shutil.rmtree(temp_profile)
		except:
			pass


def export_chromium_profile(profile: Path, out_dir: Path, manifest: Dict) -> None:
	ensure_dir(out_dir)
	key = load_chromium_key(profile)
	if key:
		passwords = []
		logins_db = profile / "Login Data"
		if logins_db.exists():
			with sqlite3.connect(logins_db) as conn:
				for origin, username, pwd in conn.execute(
					"SELECT origin_url, username_value, password_value FROM logins"
				):
					try:
						plaintext = decrypt_chromium_value(pwd, key).decode("utf-8", errors="ignore")
						passwords.append({"origin": origin, "username": username, "password": plaintext})
					except Exception:
						continue
		(out_dir / "passwords.json").write_text(json.dumps(passwords, indent=2), encoding="utf-8")
		manifest.setdefault("password_exports", []).append(str((out_dir / "passwords.json").relative_to(out_dir.parent.parent)))

		cookies = []
		v20_skipped = 0
		v10_exported = 0
		# Check both old and new cookie locations (newer Chrome uses Network subfolder)
		cookies_db = profile / "Network" / "Cookies"
		if not cookies_db.exists():
			cookies_db = profile / "Cookies"
		
		if cookies_db.exists():
			with sqlite3.connect(cookies_db) as conn:
				for host, name, value, enc_value, path, expires, secure, httponly in conn.execute(
					"SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly FROM cookies"
				):
					try:
						# Check if this is v20 App-Bound encryption (cannot decrypt)
						if enc_value and enc_value[:3] == b"v20":
							v20_skipped += 1
							continue  # Skip v20 cookies
						
						decrypted_bytes = decrypt_chromium_value(enc_value, key) if enc_value else value.encode("utf-8")
						# Windows Chromium cookies have a 32-byte binary prefix - strip it
						if len(decrypted_bytes) > 32 and not all(32 <= b <= 126 for b in decrypted_bytes[:32]):
							decrypted = decrypted_bytes[32:].decode("utf-8", errors="ignore")
						else:
							decrypted = decrypted_bytes.decode("utf-8", errors="ignore")
						v10_exported += 1
					except Exception:
						decrypted = value
					cookies.append(
						{
							"host": host,
							"name": name,
							"value": decrypted,
							"path": path,
							"expires_utc": expires,
							"secure": bool(secure),
							"httponly": bool(httponly),
						}
					)
			
			if v20_skipped > 0:
				print()
				log.warning(f"⚠️  IMPORTANT: {v20_skipped} cookies use v20 App-Bound encryption")
				log.warning(f"   This is a security feature in Chrome/Brave 127+ that prevents")
				log.warning(f"   third-party tools from reading encrypted cookies.")
				log.warning(f"")
				log.warning(f"   Unfortunately, login cookies (SID, __Secure-*PSID, etc.) are")
				log.warning(f"   typically v20-encrypted, so automatic login migration isn't possible.")
				log.warning(f"")
				log.warning(f"   ✅ Successfully exported {v10_exported} cookies with v10 encryption")
				log.warning(f"   ❌ Skipped {v20_skipped} v20-encrypted cookies (includes login cookies)")
				log.warning(f"")
				log.warning(f"   🔧 WORKAROUNDS for login migration:")
				log.warning(f"   1. Log in manually on Linux (recommended)")
				log.warning(f"   2. Use a browser extension like 'EditThisCookie' to export/import")
				log.warning(f"   3. Downgrade to older Brave version (not recommended)")
				print()
		else:
			log.warning(f"No cookies database found for profile {profile.name}")
		(out_dir / "cookies.json").write_text(json.dumps(cookies, indent=2), encoding="utf-8")
		manifest.setdefault("cookie_exports", []).append(str((out_dir / "cookies.json").relative_to(out_dir.parent.parent)))


def export_firefox_profile(profile: Path, out_dir: Path, manifest: Dict) -> None:
	ensure_dir(out_dir)
	manifest.setdefault("firefox_profiles", []).append(profile.name)


def sha256_file(path: Path) -> str:
	h = hashlib.sha256()
	with path.open("rb") as fh:
		for chunk in iter(lambda: fh.read(1024 * 1024), b""):
			h.update(chunk)
	return h.hexdigest()


def compute_hashes(root: Path, *, exclude_rel_paths: Optional[Set[str]] = None) -> Dict[str, str]:
	result: Dict[str, str] = {}
	exclude_rel_paths = exclude_rel_paths or set()
	for file in sorted(p for p in root.rglob("*") if p.is_file()):
		rel = file.relative_to(root).as_posix()
		if rel in exclude_rel_paths:
			continue
		result[rel] = sha256_file(file)
	return result


def check_running_browsers() -> List[str]:
	if psutil is None:
		log.warning("psutil not installed; cannot check running browser processes.")
		return []
	names = []
	for proc in psutil.process_iter(["name"]):
		name = proc.info.get("name")
		if not name:
			continue
		for b in BROWSERS:
			if name.lower() in {p.lower() for p in b.process_names}:
				names.append(name)
	return sorted(set(names))


def pack_archive(source_dir: Path, dest: Path, passphrase: Optional[str]) -> None:
	if passphrase and AESGCM is None:
		friendly_error_with_autofix(
			"no_cryptography",
			can_fix=True,
			fix_func=lambda: auto_install_package("cryptography"),
			fix_prompt="Would you like me to install it now?"
		)
	tmp_zip = dest.with_suffix(".zip")
	with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
		for file in source_dir.rglob("*"):
			if file.is_file():
				zf.write(file, file.relative_to(source_dir))
	if not passphrase:
		tmp_zip.rename(dest)
		return

	salt = os.urandom(SALT_LEN)
	key = derive_key_scrypt(passphrase, salt)
	nonce = os.urandom(NONCE_LEN)
	aesgcm = AESGCM(key)
	data = tmp_zip.read_bytes()
	cipher = aesgcm.encrypt(nonce, data, None)
	# Format: MAGIC + salt + nonce + ciphertext
	payload = ARCHIVE_MAGIC + salt + nonce + cipher
	dest.write_bytes(payload)
	tmp_zip.unlink()
	log.info(f"Archive encrypted with scrypt KDF (salt={salt.hex()[:16]}...)")


def unpack_archive(archive: Path, dest_dir: Path, passphrase: Optional[str]) -> None:
	try:
		raw = archive.read_bytes()
	except FileNotFoundError:
		# Try to find similar files to suggest
		similar = find_similar_files(archive.name, archive.parent)
		suggestion = ERROR_MESSAGES["archive_not_found"]["suggestion"]
		if similar:
			suggestion += f"\n\n📁 Files in this folder that might be your backup:\n   " + "\n   ".join(similar)
		friendly_error(
			ERROR_MESSAGES["archive_not_found"]["message"],
			suggestion,
			f"File: {archive}"
		)
	except PermissionError:
		friendly_error(**ERROR_MESSAGES["permission_denied"], details=f"File: {archive}")
	
	if passphrase:
		if AESGCM is None:
			friendly_error_with_autofix(
				"no_cryptography",
				can_fix=True,
				fix_func=lambda: auto_install_package("cryptography"),
				fix_prompt="Would you like me to install it now?"
			)
		try:
			# Check for new format with magic header
			if raw.startswith(ARCHIVE_MAGIC):
				offset = len(ARCHIVE_MAGIC)
				salt = raw[offset:offset + SALT_LEN]
				nonce = raw[offset + SALT_LEN:offset + SALT_LEN + NONCE_LEN]
				cipher = raw[offset + SALT_LEN + NONCE_LEN:]
				key = derive_key_scrypt(passphrase, salt)
			else:
				# Legacy format (SHA-256 key, nonce + ciphertext)
				log.warning("Legacy archive format detected (no scrypt KDF)")
				key = hashlib.sha256(passphrase.encode("utf-8")).digest()
				nonce, cipher = raw[:NONCE_LEN], raw[NONCE_LEN:]
			aesgcm = AESGCM(key)
			data = aesgcm.decrypt(nonce, cipher, None)
		except Exception as e:
			if "tag" in str(e).lower() or "decrypt" in str(e).lower() or "authentication" in str(e).lower():
				# Offer to retry with a new passphrase
				print()
				print("=" * 60)
				print("  ❌ WRONG PASSWORD")
				print("=" * 60)
				print()
				print("  The password you entered is incorrect.")
				print()
				if ask_yes_no("  Would you like to try a different password?"):
					new_pass = getpass.getpass("  Enter password: ")
					if new_pass:
						# Retry with new passphrase
						unpack_archive(archive, dest_dir, new_pass)
						return
				friendly_error(**ERROR_MESSAGES["wrong_passphrase"], details=str(e))
			else:
				friendly_error(**ERROR_MESSAGES["corrupted_archive"], details=str(e))
	else:
		data = raw
	
	try:
		with tempfile.TemporaryDirectory() as tmp:
			tmp_path = Path(tmp) / "payload.zip"
			tmp_path.write_bytes(data)
			try:
				with zipfile.ZipFile(tmp_path, "r") as zf:
					zf.extractall(dest_dir)
			except zipfile.BadZipFile:
				# Not a valid zip, might need passphrase
				if not passphrase:
					print()
					print("=" * 60)
					print("  🔒 ENCRYPTED BACKUP DETECTED")
					print("=" * 60)
					print()
					print("  This backup file appears to be password-protected.")
					print()
					if ask_yes_no("  Do you have the password? Enter it now?"):
						new_pass = getpass.getpass("  Enter password: ")
						if new_pass:
							unpack_archive(archive, dest_dir, new_pass)
							return
					friendly_error(
						"Cannot open encrypted backup without password.",
						"You need the password that was used when creating the backup.\n\nIf you don't remember the password, unfortunately the backup cannot be opened.",
						"The file is encrypted with AES-256-GCM."
					)
				else:
					friendly_error(**ERROR_MESSAGES["corrupted_archive"])
	except PermissionError:
		friendly_error(**ERROR_MESSAGES["permission_denied"], details=f"Cannot write to: {dest_dir}")
	except OSError as e:
		if "No space" in str(e) or "disk" in str(e).lower():
			friendly_error(**ERROR_MESSAGES["disk_full"], details=str(e))
		raise


def detect_available_browsers() -> List[BrowserConfig]:
	present = []
	for b in BROWSERS:
		base = b.win_base if WINDOWS else b.linux_base
		if base.exists():
			present.append(b)
	return present


def is_chromium_profile(path: Path) -> bool:
	"""Check if a directory is an actual Chromium user profile, not an internal folder."""
	name = path.name
	# Real profiles are: Default, Profile 1, Profile 2, ..., Guest Profile, System Profile
	if name == "Default" or name == "Guest Profile" or name == "System Profile":
		return True
	if name.startswith("Profile ") and name[8:].isdigit():
		return True
	# Also check for Preferences file which exists in real profiles
	if (path / "Preferences").exists():
		return True
	return False


def get_chromium_profiles(base: Path) -> List[Path]:
	"""Get list of actual user profile directories for a Chromium browser."""
	profiles = []
	for p in sorted(base.glob("*")):
		if p.is_dir() and is_chromium_profile(p):
			profiles.append(p)
	return profiles


def export_cmd(args: argparse.Namespace) -> None:
	if not WINDOWS:
		friendly_error(**ERROR_MESSAGES["wrong_platform_export"])
	running = check_running_browsers()
	if running and not args.force:
		# Offer to close browsers automatically
		print()
		print("=" * 60)
		print("  ⚠️  BROWSERS ARE RUNNING")
		print("=" * 60)
		print()
		print(f"  The following browsers are still open: {', '.join(running)}")
		print()
		print("  Exporting while browsers are running can cause problems")
		print("  (some files may be locked or incomplete).")
		print()
		
		if psutil is not None:
			if ask_yes_no("  Would you like me to close them automatically?"):
				if auto_kill_browsers(running):
					# Re-check if browsers are still running
					time.sleep(1)
					still_running = check_running_browsers()
					if not still_running:
						print("  ✅ All browsers closed. Continuing with export...")
						print()
					else:
						print(f"  ⚠️  Some browsers are still running: {', '.join(still_running)}")
						if not ask_yes_no("  Continue anyway (may have issues)?", default=False):
							friendly_error(
								"Please close all browsers manually and try again.",
								"Make sure to check the system tray (bottom right corner)\nfor any hidden browser windows.",
							)
			else:
				if not ask_yes_no("  Continue anyway (may have issues)?", default=False):
					friendly_error(
						"Export cancelled.",
						"Close all browser windows and try again.",
					)
		else:
			# psutil not available, can't auto-kill
			if ask_yes_no("  Continue anyway (may have issues)?", default=False):
				pass  # Continue
			else:
				friendly_error(
					ERROR_MESSAGES["browsers_running"]["message"],
					ERROR_MESSAGES["browsers_running"]["suggestion"],
					f"Running browsers: {', '.join(running)}"
				)
	
	# Gather available browsers with their profiles
	available = detect_available_browsers()
	browsers_with_profiles = []
	for browser in available:
		base = browser.win_base
		if not base.exists():
			continue
		if browser.kind == "firefox":
			profiles = parse_firefox_profiles(base)
		else:
			profiles = get_chromium_profiles(base)
		if profiles:
			size_mb = get_browser_size(browser, profiles)
			browsers_with_profiles.append((browser, profiles, size_mb))
	
	if not browsers_with_profiles:
		friendly_error(**ERROR_MESSAGES["no_browsers_found"])
	
	# Interactive selection or --only flag
	if args.only:
		only_set = {b.strip().lower() for b in args.only.split(",")}
		browsers_with_profiles = [(b, p, s) for b, p, s in browsers_with_profiles if b.name.lower() in only_set]
		if not browsers_with_profiles:
			available_names = ", ".join(b.name for b in detect_available_browsers())
			friendly_error(
				f"No browsers match '{args.only}'.",
				f"Check your spelling. Available browsers: {available_names}\n\nExample: --only chrome,brave",
			)
		selected_browsers = {b.name: p for b, p, s in browsers_with_profiles}
	else:
		# Interactive browser selection
		selected_names = interactive_browser_selection(browsers_with_profiles)
		if not selected_names:
			log.info("Export cancelled.")
			return
		
		# Filter to selected browsers
		selected_browsers = {}
		for browser, profiles, size_mb in browsers_with_profiles:
			if browser.name in selected_names:
				# Interactive profile selection if --select-profiles or multiple profiles
				if getattr(args, "select_profiles", False) and len(profiles) > 1:
					chosen_profiles = interactive_profile_selection(browser.name, profiles)
					if chosen_profiles:
						selected_browsers[browser.name] = chosen_profiles
				else:
					selected_browsers[browser.name] = profiles
		
		if not selected_browsers:
			log.info("No browsers selected. Export cancelled.")
			return
	
	workspace = Path(args.workspace).absolute()
	ensure_dir(workspace)
	out_dir = workspace / f"aurka_export_{human_time()}"
	if args.dry_run:
		log.info(f"[dry-run] Would stage export at {out_dir}")
		for bname, profiles in selected_browsers.items():
			for p in profiles:
				log.info(f"[dry-run] Would export {bname}/{p.name}")
		return
	ensure_dir(out_dir)

	manifest: Dict = {
		"generated": human_time(),
		"host": platform.node(),
		"browsers": [],
		"hashes": {},
	}
	total_profiles = 0
	for browser in available:
		if browser.name not in selected_browsers:
			continue
		browser_entry = {"name": browser.name, "profiles": []}
		base = browser.win_base
		profiles = selected_browsers[browser.name]

		for profile in profiles:
			if not profile.is_dir():
				continue
			log.info(f"Exporting {browser.name} profile: {profile.name}")
			staged_profile = out_dir / browser.name / profile.name
			try:
				shutil.copytree(profile, staged_profile / "profile", dirs_exist_ok=True)
			except Exception as e:
				log.warning(f"Failed to copy {profile}: {e}; skipping")
				continue
			# Chromium uses a per-install key stored in User Data/Local State; stage it alongside
			# the copied profile so decryption works without touching live files.
			local_state = base / "Local State"
			if browser.kind == "chromium" and local_state.exists():
				shutil.copy2(local_state, staged_profile / "Local State")
			if browser.kind == "chromium":
				export_chromium_profile(staged_profile / "profile", staged_profile, manifest)
			else:
				export_firefox_profile(staged_profile / "profile", staged_profile, manifest)
			browser_entry["profiles"].append(profile.name)
			total_profiles += 1
		manifest["browsers"].append(browser_entry)

	manifest_path = out_dir / "manifest.json"
	manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
	# Exclude manifest.json from the hash list to avoid self-referential hashing.
	manifest["hashes"] = compute_hashes(out_dir, exclude_rel_paths={"manifest.json"})
	manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
	archive = Path(args.archive).absolute()
	pack_archive(out_dir, archive, args.passphrase)
	log.info(f"Export complete: {total_profiles} profile(s) -> {archive}")

	# Cleanup staging unless --keep-staging
	if not args.keep_staging:
		shutil.rmtree(out_dir, ignore_errors=True)
		log.info("Staging directory cleaned up")
	else:
		log.info(f"Staging kept at {out_dir}")


def import_cmd(args: argparse.Namespace) -> None:
	if not LINUX:
		friendly_error(**ERROR_MESSAGES["wrong_platform_import"])
	archive = Path(args.archive).absolute()
	if not archive.exists():
		# Check for common mistakes
		suggestion = ERROR_MESSAGES["archive_not_found"]["suggestion"]
		# Check if file exists in current directory with different case
		current_dir = Path.cwd()
		similar_files = [f.name for f in current_dir.glob("*.bin")] + [f.name for f in current_dir.glob("*aurka*")]
		if similar_files:
			suggestion += f"\n\nFiles in current folder: {', '.join(similar_files[:5])}"
		friendly_error(
			f"Cannot find file: {args.archive}",
			suggestion,
			f"Looking for: {archive}"
		)
	staging = Path(tempfile.mkdtemp(prefix="aurka_import_"))
	unpack_archive(archive, staging, args.passphrase)
	try:
		manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
	except (FileNotFoundError, json.JSONDecodeError):
		shutil.rmtree(staging, ignore_errors=True)
		friendly_error(**ERROR_MESSAGES["corrupted_archive"])
	if "hashes" in manifest:
		current = compute_hashes(staging, exclude_rel_paths={"manifest.json"})
		if current != manifest["hashes"]:
			shutil.rmtree(staging, ignore_errors=True)
			friendly_error(**ERROR_MESSAGES["integrity_failed"])
	
	# Interactive selection or --only flag
	browsers_in_archive = manifest.get("browsers", [])
	if getattr(args, "only", None):
		only_set = {b.strip().lower() for b in args.only.split(",")}
		selected = [(b["name"], b.get("profiles", [])) for b in browsers_in_archive if b["name"].lower() in only_set]
		if not selected:
			available_in_archive = ", ".join(b["name"] for b in browsers_in_archive)
			shutil.rmtree(staging, ignore_errors=True)
			friendly_error(
				f"No browsers match '{args.only}' in this backup.",
				f"This backup contains: {available_in_archive}\n\nExample: --only {browsers_in_archive[0]['name'] if browsers_in_archive else 'chrome'}",
			)
	else:
		# Interactive selection
		selected = interactive_import_selection(manifest)
		if not selected:
			log.info("Import cancelled.")
			shutil.rmtree(staging, ignore_errors=True)
			return
	
	selected_dict = {name: profiles for name, profiles in selected}
	
	for browser_entry in browsers_in_archive:
		name = browser_entry["name"]
		if name not in selected_dict:
			continue
		cfg = next((b for b in BROWSERS if b.name == name), None)
		if not cfg:
			log.warning(f"Skip unknown browser {name}")
			continue
		base = cfg.linux_base
		ensure_dir(base)
		profiles_to_import = selected_dict[name]
		for profile_name in profiles_to_import:
			src_profile = staging / name / profile_name / "profile"
			dest_profile = base / profile_name
			if dest_profile.exists():
				backup = dest_profile.with_suffix(f".bak-{human_time()}")
				log.info(f"Existing profile detected, backing up to {backup}")
				if not args.dry_run:
					shutil.copytree(dest_profile, backup, dirs_exist_ok=True)
				if not args.overwrite:
					log.warning(f"Skip restore for {dest_profile}; use --overwrite to replace")
					continue
			log.info(f"Restoring {name} profile {profile_name} -> {dest_profile}")
			if not args.dry_run:
				shutil.copytree(src_profile, dest_profile, dirs_exist_ok=True)
				set_restrictive_permissions(dest_profile)
			
			# Set the browser name for encryption key derivation
			set_encryption_browser(name)
			
			# Automatically inject cookies into the browser database
			cookies_json = staging / name / profile_name / "cookies.json"
			if cookies_json.exists() and not args.dry_run:
				log.info(f"Injecting cookies into browser database...")
				cookie_count = import_cookies_to_linux_browser(cookies_json, dest_profile)
				if cookie_count > 0:
					log.info(f"✅ {cookie_count} cookies restored - your logins should work!")
			
			# Automatically inject passwords into the browser database
			passwords_json = staging / name / profile_name / "passwords.json"
			if passwords_json.exists() and not args.dry_run:
				log.info(f"Injecting passwords into browser database...")
				password_count = import_passwords_to_linux_browser(passwords_json, dest_profile)
				if password_count > 0:
					log.info(f"✅ {password_count} passwords restored!")

		# Drop decrypted exports for manual import (passwords/cookies) as backup
		extras_dir = staging / name
		if extras_dir.exists():
			for item in extras_dir.glob("*/passwords.json"):
				dest = base / f"{item.parent.name}_passwords.json"
				if not args.dry_run:
					shutil.copy2(item, dest)
					set_restrictive_permissions(dest)
				log.info(f"Password backup at {dest}")
			# Still copy cookies.json for reference
			for item in extras_dir.glob("*/cookies.json"):
				dest = base / f"{item.parent.name}_cookies.json"
				if not args.dry_run:
					shutil.copy2(item, dest)
					set_restrictive_permissions(dest)
				log.info(f"Cookies backup at {dest}")
	# Cleanup staging
	shutil.rmtree(staging, ignore_errors=True)
	log.info("Import complete. Start the browser and select the restored profile.")


def verify_cmd(args: argparse.Namespace) -> None:
	archive = Path(args.archive).absolute()
	if not archive.exists():
		# Try to find similar files to suggest
		similar = find_similar_files(archive.name, archive.parent)
		suggestion = ERROR_MESSAGES["archive_not_found"]["suggestion"]
		if similar:
			suggestion += f"\n\n📁 Did you mean one of these?\n   • " + "\n   • ".join(similar)
		friendly_error(
			ERROR_MESSAGES["archive_not_found"]["message"],
			suggestion,
			f"File: {archive}"
		)
	staging = Path(tempfile.mkdtemp(prefix="aurka_verify_"))
	try:
		unpack_archive(archive, staging, args.passphrase)
		try:
			manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
		except (FileNotFoundError, json.JSONDecodeError):
			friendly_error(**ERROR_MESSAGES["corrupted_archive"])
		if "hashes" in manifest:
			current = compute_hashes(staging, exclude_rel_paths={"manifest.json"})
			if current != manifest["hashes"]:
				friendly_error(**ERROR_MESSAGES["integrity_failed"])
		print()
		print("=" * 60)
		print("  ✅ VERIFICATION PASSED")
		print("=" * 60)
		print()
		print("  The backup file is valid and ready to import.")
		print()
		browsers = manifest.get("browsers", [])
		if browsers:
			print("  Contents:")
			for b in browsers:
				profiles = b.get("profiles", [])
				print(f"    • {b['name'].capitalize()}: {len(profiles)} profile(s)")
		print()
		print("=" * 60)
	except SystemExit:
		raise
	except UserError:
		raise
	except Exception as exc:
		friendly_error(
			"Verification failed.",
			"The backup file may be corrupted or encrypted.\nIf encrypted, add --passphrase YOUR_PASSWORD",
			str(exc)
		)
	finally:
		shutil.rmtree(staging, ignore_errors=True)


def list_cmd(args: argparse.Namespace) -> None:
	"""List detected browsers and profiles without exporting."""
	available = detect_available_browsers()
	if not available:
		log.info("No supported browsers found.")
		return
	for browser in available:
		base = browser.win_base if WINDOWS else browser.linux_base
		if browser.kind == "firefox":
			profiles = parse_firefox_profiles(base)
		else:
			profiles = get_chromium_profiles(base)
		
		# Get browser version
		version = get_browser_version(browser)
		version_str = f" [v{version}]" if version else ""
		
		# Check cookie location for Chromium browsers
		cookie_location = ""
		if browser.kind == "chromium" and profiles:
			sample_profile = profiles[0]
			if (sample_profile / "Network" / "Cookies").exists():
				cookie_location = " (cookies: Network/)"
			elif (sample_profile / "Cookies").exists():
				cookie_location = " (cookies: legacy)"
		
		log.info(f"{browser.name} ({browser.kind}){version_str}: {len(profiles)} profile(s){cookie_location}")
		for p in profiles:
			size_mb = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 * 1024)
			log.info(f"  - {p.name} ({size_mb:.1f} MB)")


def import_cookies_cmd(args: argparse.Namespace) -> None:
	"""Import cookies from Cookie-Editor JSON file into a browser."""
	json_path = Path(args.json_file).resolve()
	if not json_path.exists():
		friendly_error(
			f"Cookie file not found: {json_path}",
			"Make sure the file path is correct.",
			""
		)
	
	# Determine browser profile path
	browser = args.browser.lower()
	profile_name = args.profile
	
	# Browser base paths for Linux
	linux_paths = {
		"brave": Path.home() / ".config" / "BraveSoftware" / "Brave-Browser",
		"chrome": Path.home() / ".config" / "google-chrome",
		"chromium": Path.home() / ".config" / "chromium",
		"edge": Path.home() / ".config" / "microsoft-edge",
	}
	
	# Browser base paths for Windows
	win_paths = {
		"brave": Path(os.environ.get("LOCALAPPDATA", "")) / "BraveSoftware" / "Brave-Browser" / "User Data",
		"chrome": Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data",
		"chromium": Path(os.environ.get("LOCALAPPDATA", "")) / "Chromium" / "User Data",
		"edge": Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data",
	}
	
	paths = win_paths if WINDOWS else linux_paths
	base_path = paths.get(browser)
	
	if not base_path or not base_path.exists():
		friendly_error(
			f"Browser not found: {browser}",
			f"Make sure {browser.capitalize()} is installed.\nLooked in: {base_path}",
			""
		)
	
	profile_path = base_path / profile_name
	if not profile_path.exists():
		# Try to list available profiles
		profiles = [d.name for d in base_path.iterdir() if d.is_dir() and (d / "Cookies").exists() or (d / "Network" / "Cookies").exists()]
		friendly_error(
			f"Profile '{profile_name}' not found in {browser}",
			f"Available profiles: {', '.join(profiles) if profiles else 'none'}",
			""
		)
	
	# Check if browser is running
	running = check_running_browsers()
	browser_running = any(browser in r.lower() for r in running)
	if browser_running:
		print()
		print(f"  ⚠️  {browser.capitalize()} appears to be running!")
		print(f"  Close all {browser.capitalize()} windows before importing cookies.")
		print()
		if not ask_yes_no("Close browser and continue?", default=True):
			print("  Cancelled.")
			return
		# Try to close browser
		close_running_browsers()
		time.sleep(2)
	
	# Parse filter domains
	filter_domains = None
	if args.filter:
		filter_domains = [d.strip() for d in args.filter.split(",") if d.strip()]
		print(f"\n  Filtering for domains: {', '.join(filter_domains)}\n")
	
	# Import cookies
	print()
	print(f"  📥 Importing cookies into {browser.capitalize()} / {profile_name}...")
	print()
	
	imported = import_cookies_from_extension_json(json_path, profile_path, filter_domains)
	
	if imported > 0:
		print()
		print("=" * 60)
		print(f"  ✅ Successfully imported {imported} cookies!")
		print("=" * 60)
		print()
		print(f"  Now open {browser.capitalize()} and check your logins.")
		print("  If sites are still logged out, try refreshing the page.")
		print()
	else:
		print()
		print("  ❌ No cookies were imported. Check the JSON file format.")
		print()


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
	p = argparse.ArgumentParser(description="Browser migration helper")
	p.add_argument("--verbose", "-v", action="store_true", help="Enable verbose/debug output")
	sub = p.add_subparsers(dest="cmd", required=True)

	# List command
	lst = sub.add_parser("list", help="List detected browsers and profiles")
	lst.set_defaults(func=list_cmd)

	exp = sub.add_parser("export", help="Export browser data on Windows")
	exp.add_argument("--workspace", default=str(Path(__file__).resolve().parent), help="Base workspace to assemble export staging (will create aurka_export_<ts>)")
	exp.add_argument("--archive", default=f"aurka-{human_time()}.bin", help="Archive path to write")
	exp.add_argument("--passphrase", help="Encrypt archive with passphrase (AES-GCM + scrypt)")
	exp.add_argument("--only", help="Comma-separated list of browsers to export (e.g., chrome,firefox). Skips interactive menu.")
	exp.add_argument("--select-profiles", action="store_true", help="Also select individual profiles within each browser")
	exp.add_argument("--keep-staging", action="store_true", help="Keep staging directory after archive is created")
	exp.add_argument("--force", action="store_true", help="Proceed even if browsers appear to be running (may risk locked files)")
	exp.add_argument("--dry-run", action="store_true", help="Show actions without copying or writing")
	exp.set_defaults(func=export_cmd)

	imp = sub.add_parser("import", help="Import browser data on Linux")
	imp.add_argument("archive", help="Archive produced by export")
	imp.add_argument("--passphrase", help="Passphrase used during export")
	imp.add_argument("--only", help="Comma-separated list of browsers to import (e.g., chrome,firefox). Skips interactive menu.")
	imp.add_argument("--overwrite", action="store_true", help="Overwrite existing profiles")
	imp.add_argument("--dry-run", action="store_true", help="Show actions without writing")
	imp.set_defaults(func=import_cmd)

	ver = sub.add_parser("verify", help="Verify archive readability")
	ver.add_argument("archive", help="Archive file")
	ver.add_argument("--passphrase", help="Passphrase if encrypted")
	ver.set_defaults(func=verify_cmd)

	# Import cookies from browser extension JSON
	icook = sub.add_parser("import-cookies", help="Import cookies from Cookie-Editor JSON file")
	icook.add_argument("json_file", help="Path to the cookies JSON file from Cookie-Editor extension")
	icook.add_argument("--browser", choices=["brave", "chrome", "chromium", "edge"], default="brave",
					   help="Target browser to import cookies into (default: brave)")
	icook.add_argument("--profile", default="Default", help="Profile name to import into (default: Default)")
	icook.add_argument("--filter", help="Comma-separated domain patterns to import (e.g., 'google.com,youtube.com')")
	icook.set_defaults(func=import_cookies_cmd)

	return p.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None) -> None:
	try:
		# Check requirements first before doing anything
		check_requirements(auto_fix=True)
		
		args = parse_args(argv)
		if getattr(args, "verbose", False):
			logging.getLogger().setLevel(logging.DEBUG)
			log.setLevel(logging.DEBUG)
		if getattr(args, "passphrase", None) is None and getattr(args, "cmd", "") == "export":
			# Prompting reduces accidental plaintext exports.
			pw = getpass.getpass("Passphrase (leave blank for none): ")
			args.passphrase = pw or None
		args.func(args)
	except KeyboardInterrupt:
		print("\n\n  Cancelled by user.\n")
		sys.exit(1)
	except PermissionError as e:
		friendly_error(**ERROR_MESSAGES["permission_denied"], details=str(e))
	except OSError as e:
		if "No space" in str(e) or "disk" in str(e).lower():
			friendly_error(**ERROR_MESSAGES["disk_full"], details=str(e))
		else:
			friendly_error(
				"A system error occurred.",
				"Try running the command again. If the problem persists,\ncheck that you have write permissions and enough disk space.",
				str(e)
			)
	except Exception as e:
		# Catch-all for unexpected errors
		friendly_error(
			"An unexpected error occurred.",
			"Please try again. If this keeps happening, report the error.\n\nFor help, include the technical details below.",
			f"{type(e).__name__}: {e}"
		)


if __name__ == "__main__":
	main()
