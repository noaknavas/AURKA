# 🚀 AURKA - Browser Migration Made Easy

**Moving from Windows to Linux?** This tool helps you bring your browser data (bookmarks, history, passwords, cookies) with you — safely and easily.

---

## 🤔 What Does This Tool Do?

When you switch from Windows to Linux, your browsers (Chrome, Edge, Brave, Firefox) don't automatically transfer your:
- ✅ Bookmarks
- ✅ Browsing history  
- ✅ Saved passwords
- ✅ Cookies (login sessions)
- ✅ Extensions and settings

**AURKA** packages all this data on your Windows PC, creates a secure backup file, and helps you restore it on your new Linux system.

---

## 📋 Before You Start (Checklist)

Make sure you have these ready:

| Requirement | How to Check | How to Get It |
|-------------|--------------|---------------|
| Windows PC (to export from) | You're using it! | — |
| Linux PC (to import to) | — | — |
| Python installed | Open terminal, type `python --version` | [Download Python](https://python.org/downloads) |
| Internet connection | To install dependencies | — |

### Installing Python (if you don't have it)

**On Windows:**
1. Go to [python.org/downloads](https://python.org/downloads)
2. Download the latest version
3. Run the installer
4. ⚠️ **Important:** Check the box that says "Add Python to PATH"
5. Click "Install Now"

**On Linux (Ubuntu/Debian):**
```bash
sudo apt update
sudo apt install python3 python3-pip
```

---

## 🏁 Quick Start Guide

### Step 1: Download AURKA

Download the `AURKA.py` file and `requirements.txt` to a folder on your Windows PC.  
Example: `C:\Users\YourName\Downloads\aurka\`

### Step 2: Open a Terminal

**On Windows:**
1. Press `Win + R`
2. Type `cmd` and press Enter
3. Navigate to your folder:
   ```
   cd C:\Users\YourName\Downloads\aurka
   ```

### Step 3: Install Required Packages

Run this command (only needed once):
```
pip install -r requirements.txt
```

You should see something like:
```
Successfully installed cryptography-41.0.0 psutil-5.9.0
```

### Step 4: Close Your Browsers

⚠️ **Important:** Close Chrome, Edge, Brave, and Firefox before continuing.  
The tool can't read browser data while browsers are running.

### Step 5: See What Will Be Exported

Run this to preview what the tool found:
```
python AURKA.py list
```

You'll see something like:
```
INFO: chrome (chromium): 2 profile(s)
INFO:   - Default (245.3 MB)
INFO:   - Profile 1 (12.1 MB)
INFO: firefox (firefox): 1 profile(s)
INFO:   - abc123.default-release (89.4 MB)
```

### Step 6: Export Your Data

Run this command:
```
python AURKA.py export --archive my-browser-backup.bin
```

**You'll see an interactive menu to choose which browsers to export:**
```
============================================================
       🌐 AURKA - Browser Selection
============================================================

  [1] Chrome     - 4 profiles (621.5 MB)
  [2] Edge       - 1 profile  (4.0 MB)
  [3] Brave      - 1 profile  (196.8 MB)

------------------------------------------------------------
  [A] Select ALL browsers
  [Q] Quit / Cancel
------------------------------------------------------------

Enter your choice (e.g., 1,3 or A for all): 
```

**How to choose:**
- Type `1` to export only Chrome
- Type `1,3` to export Chrome and Brave
- Type `A` to export all browsers
- Type `Q` to cancel

**Want to choose specific profiles?** Add `--select-profiles`:
```
python AURKA.py export --archive backup.bin --select-profiles
```
This shows an extra menu for each browser where you can pick individual profiles.

Next, the tool will ask for a password to protect your backup:
```
Passphrase (leave blank for none): 
```

**Tip:** Use a password you'll remember! You'll need it to import on Linux.

When complete, you'll see:
```
INFO: Export complete: 3 profile(s) -> my-browser-backup.bin
```

**Advanced: Skip the menu with `--only`:**
```
python AURKA.py export --archive backup.bin --only chrome,firefox
```

### Step 7: Transfer the Backup File

Copy `my-browser-backup.bin` to your Linux PC using:
- USB drive
- Cloud storage (Google Drive, Dropbox, etc.)
- Network transfer

### Step 8: Import on Linux

On your Linux PC, open a terminal and navigate to where you saved the file:
```bash
cd ~/Downloads
pip3 install -r requirements.txt
python3 AURKA.py import my-browser-backup.bin --overwrite
```

Enter the same password you used during export.

You'll see:
```
INFO: Restoring chrome profile Default -> /home/yourname/.config/google-chrome/Default
INFO: Import complete. Start the browser and select the restored profile.
```

### Step 9: Open Your Browser

Launch Chrome, Firefox, or whichever browser you migrated. Your bookmarks, history, and settings should be there!

---

## ❓ Troubleshooting

### "Python is not recognized"
**Problem:** Windows doesn't know where Python is installed.  
**Solution:** Reinstall Python and check "Add Python to PATH" during installation.

### "Browsers appear to be running"
**Problem:** A browser is still open in the background.  
**Solution:** 
1. Close all browser windows
2. Open Task Manager (`Ctrl + Shift + Esc`)
3. End any Chrome, Edge, Brave, or Firefox processes
4. Try again

### "Archive not found"
**Problem:** The tool can't find your backup file.  
**Solution:** Make sure you're in the same folder as the `.bin` file, or use the full path:
```
python AURKA.py import C:\Users\YourName\Downloads\my-browser-backup.bin
```

### "Integrity check failed"
**Problem:** The backup file may be corrupted.  
**Solution:** Transfer the file again and retry. Avoid renaming or editing the `.bin` file.

### "Passphrase incorrect" / Decryption failed
**Problem:** Wrong password entered.  
**Solution:** Make sure you're using the exact same password from the export step.

### Passwords not showing in browser
**Problem:** Linux browsers use a different security system than Windows.  
**Solution:** The tool exports your passwords to a JSON file. You can:
1. Open Chrome and go to `chrome://settings/passwords`
2. Click the three dots menu → "Import passwords"
3. Select the `Default_passwords.json` file in your profile folder

---

## 💡 Tips

- **Always close browsers** before exporting or importing
- **Use a password** to protect your backup (it contains sensitive data!)
- **Keep a copy** of your backup file somewhere safe
- **Test with `--dry-run`** to see what will happen without making changes:
  ```
  python AURKA.py export --dry-run
  python AURKA.py import backup.bin --dry-run
  ```

---

## 📖 Command Reference

| Command | What It Does |
|---------|--------------|
| `python AURKA.py list` | Shows detected browsers and profiles |
| `python AURKA.py export --archive backup.bin` | Creates a backup file |
| `python AURKA.py verify backup.bin` | Checks if a backup file is valid |
| `python AURKA.py import backup.bin` | Restores data on Linux |

### Common Options

| Option | What It Does |
|--------|--------------|
| `--passphrase "mypassword"` | Set password without being prompted |
| `--only chrome` | Only export/import Chrome |
| `--only firefox,brave` | Only export/import Firefox and Brave |
| `--dry-run` | Preview what will happen (no changes made) |
| `--overwrite` | Replace existing profiles during import |
| `--force` | Skip the "browser is running" check |
| `--verbose` or `-v` | Show detailed progress information |

---

## 🔒 Is My Data Safe?

Yes! Here's how AURKA protects your data:

- **Never touches your original files** — works on copies only
- **Encrypts your backup** with a password you choose
- **Creates backups** of existing Linux profiles before overwriting
- **Deletes temporary files** after creating the archive
- **Sets secure permissions** on restored files (Linux only)

---

## 🆘 Need Help?

If you run into issues:
1. Try running with `--verbose` to see more details
2. Make sure all browsers are completely closed
3. Check that you have enough disk space
4. Verify your Python installation with `python --version`

---

## 📚 Technical Details (Advanced Users)

<details>
<summary>Click to expand technical information</summary>

### Supported Browsers
- Google Chrome
- Microsoft Edge  
- Brave Browser
- Mozilla Firefox

### What Gets Migrated
- Bookmarks
- Browsing history
- Saved passwords (decrypted from Windows, exported as JSON)
- Cookies
- Extensions (profile folder copied; may need re-download)
- Settings and preferences

### Archive Format
- Unencrypted: ZIP file
- Encrypted: Custom format with scrypt key derivation
  - Header: `AURKA1\x00` (7 bytes)
  - Salt: 16 bytes (random)
  - Nonce: 12 bytes (random)
  - Payload: AES-256-GCM encrypted ZIP

### Profile Locations

**Windows:**
- Chrome: `%LOCALAPPDATA%\Google\Chrome\User Data`
- Edge: `%LOCALAPPDATA%\Microsoft\Edge\User Data`
- Brave: `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data`
- Firefox: `%APPDATA%\Mozilla\Firefox\Profiles`

**Linux:**
- Chrome: `~/.config/google-chrome`
- Edge: `~/.config/microsoft-edge`
- Brave: `~/.config/BraveSoftware/Brave-Browser`
- Firefox: `~/.mozilla/firefox`

### Password/Cookie Limitations
Chromium browsers on Windows encrypt passwords using Windows DPAPI. AURKA decrypts these during export and saves them as JSON. On Linux, you may need to manually import passwords via browser settings, as Linux uses a different keyring system.

</details>
