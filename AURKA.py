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
from typing import Dict, Iterable, List, Optional, Set

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("aurka")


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
		print(f"  [{i}] {browser.name.capitalize():10} - {len(profiles)} {profile_text} ({size_mb:.1f} MB)")
	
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
	# AES-GCM payload: v10|v11 + 12-byte nonce + ciphertext|tag
	prefix = raw[:3]
	if prefix not in (b"v10", b"v11"):
		return dpapi_decrypt(raw)
	nonce = raw[3:15]
	cipher = raw[15:]
	aesgcm = AESGCM(key)
	return aesgcm.decrypt(nonce, cipher, None)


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
		cookies_db = profile / "Cookies"
		if cookies_db.exists():
			with sqlite3.connect(cookies_db) as conn:
				for host, name, value, enc_value, path, expires, secure, httponly in conn.execute(
					"SELECT host_key, name, value, encrypted_value, path, expires_utc, is_secure, is_httponly FROM cookies"
				):
					try:
						decrypted = decrypt_chromium_value(enc_value, key).decode("utf-8", errors="ignore") if enc_value else value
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
		raise RuntimeError("Install cryptography to use encryption")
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
	raw = archive.read_bytes()
	if passphrase:
		if AESGCM is None:
			raise RuntimeError("Install cryptography to use decryption")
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
	else:
		data = raw
	with tempfile.TemporaryDirectory() as tmp:
		tmp_path = Path(tmp) / "payload.zip"
		tmp_path.write_bytes(data)
		with zipfile.ZipFile(tmp_path, "r") as zf:
			zf.extractall(dest_dir)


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
		raise SystemExit("Export must run on Windows")
	running = check_running_browsers()
	if running and not args.force:
		raise SystemExit(f"Browsers appear to be running: {', '.join(running)}. Close them or use --force (may risk locked files).")
	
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
		raise SystemExit("No browsers with profiles found to export.")
	
	# Interactive selection or --only flag
	if args.only:
		only_set = {b.strip().lower() for b in args.only.split(",")}
		browsers_with_profiles = [(b, p, s) for b, p, s in browsers_with_profiles if b.name.lower() in only_set]
		if not browsers_with_profiles:
			raise SystemExit(f"No matching browsers found for --only {args.only}")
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
		raise SystemExit("Import must run on Linux")
	archive = Path(args.archive).absolute()
	if not archive.exists():
		raise SystemExit("Archive not found")
	staging = Path(tempfile.mkdtemp(prefix="aurka_import_"))
	unpack_archive(archive, staging, args.passphrase)
	manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
	if "hashes" in manifest:
		current = compute_hashes(staging, exclude_rel_paths={"manifest.json"})
		if current != manifest["hashes"]:
			raise SystemExit("Integrity check failed: hash mismatch in unpacked archive")
	
	# Interactive selection or --only flag
	browsers_in_archive = manifest.get("browsers", [])
	if getattr(args, "only", None):
		only_set = {b.strip().lower() for b in args.only.split(",")}
		selected = [(b["name"], b.get("profiles", [])) for b in browsers_in_archive if b["name"].lower() in only_set]
		if not selected:
			raise SystemExit(f"No matching browsers found in archive for --only {args.only}")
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

		# Drop decrypted exports for manual import (passwords/cookies)
		extras_dir = staging / name
		if extras_dir.exists():
			for item in extras_dir.glob("*/passwords.json"):
				dest = base / f"{item.parent.name}_passwords.json"
				if not args.dry_run:
					shutil.copy2(item, dest)
					set_restrictive_permissions(dest)
				log.info(f"Password export placed at {dest} (import via browser CSV/JSON tools)")
			for item in extras_dir.glob("*/cookies.json"):
				dest = base / f"{item.parent.name}_cookies.json"
				if not args.dry_run:
					shutil.copy2(item, dest)
					set_restrictive_permissions(dest)
				log.info(f"Cookies export placed at {dest} (may require extension to import)")
	# Cleanup staging
	shutil.rmtree(staging, ignore_errors=True)
	log.info("Import complete. Start the browser and select the restored profile.")


def verify_cmd(args: argparse.Namespace) -> None:
	archive = Path(args.archive).absolute()
	if not archive.exists():
		raise SystemExit("Archive not found")
	staging = Path(tempfile.mkdtemp(prefix="aurka_verify_"))
	try:
		unpack_archive(archive, staging, args.passphrase)
		manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
		if "hashes" in manifest:
			current = compute_hashes(staging, exclude_rel_paths={"manifest.json"})
			if current != manifest["hashes"]:
				raise SystemExit("Integrity check failed: hash mismatch")
		log.info("Archive decrypts, extracts, and hashes match.")
	except Exception as exc:
		raise SystemExit(f"Verify failed: {exc}")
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
		log.info(f"{browser.name} ({browser.kind}): {len(profiles)} profile(s)")
		for p in profiles:
			size_mb = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 * 1024)
			log.info(f"  - {p.name} ({size_mb:.1f} MB)")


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

	return p.parse_args(argv)


def main(argv: Optional[Iterable[str]] = None) -> None:
	args = parse_args(argv)
	if getattr(args, "verbose", False):
		logging.getLogger().setLevel(logging.DEBUG)
		log.setLevel(logging.DEBUG)
	if getattr(args, "passphrase", None) is None and getattr(args, "cmd", "") == "export":
		# Prompting reduces accidental plaintext exports.
		pw = getpass.getpass("Passphrase (leave blank for none): ")
		args.passphrase = pw or None
	args.func(args)


if __name__ == "__main__":
	main()
