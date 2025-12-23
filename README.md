# AURKA - Browser Migration Tool (Windows → Linux)

A Python tool to migrate browser data from Windows to Linux, including bookmarks, history, passwords, settings, and login sessions.

## 🎯 What AURKA Does

| Data | Migration Status |
|------|------------------|
| ✅ Bookmarks | Fully migrated |
| ✅ History | Fully migrated |
| ✅ Saved Passwords | Fully migrated |
| ✅ Browser Settings | Fully migrated |
| ✅ Extensions list | Exported (need manual reinstall) |
| ⚠️ Login Sessions | Works for most sites* |

\* **Note:** Security-focused sites (Google, ChatGPT, banking sites) may require re-login due to server-side session validation. This is a security feature, not a bug.

## 📋 Supported Browsers

- **Brave** (primary focus)
- **Google Chrome**
- **Microsoft Edge**
- **Chromium**
- **Firefox** (partial support)

## 🚀 Quick Start

### Step 1: On Windows - Export Data

```powershell
# Clone or download this repo
cd path/to/aurka

# Create virtual environment (optional but recommended)
python -m venv .venv
.venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Export browser data
python AURKA.py export --only brave --archive brave_backup.bin
```

### Step 2: On Windows - Export Cookies via Extension


Since Chrome/Brave 127+, login cookies use **App-Bound encryption** that cannot be decrypted externally. Use a browser extension to export them:

1. Install **[Cookie-Editor](https://chrome.google.com/webstore/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm)** extension
2. Open any webpage (not a blank tab)
3. Click the Cookie-Editor extension icon in your browser toolbar
4. Click the 3 vertical dots (⋮) menu
5. Click **"See All Options"**
6. Scroll down to find the **"All Cookies"** box
7. In the All Cookies box, click **"Export All Cookies"** and then click **"JSON"**
   - This copies ALL your cookies to the clipboard
8. Open Notepad (or any text editor), paste (Ctrl+V), and save as `all_cookies.json`

### Step 3: Copy Files to Linux

Copy these files to your Linux machine:
- `AURKA.py`
- `brave_backup.bin`
- `cookies.json`
- `requirements.txt`

### Step 4: On Linux - Import Data

```bash
# Navigate to folder
cd /path/to/aurka

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Make sure browser is closed!
pkill -9 brave

# Import browser data (bookmarks, history, passwords, settings)
python AURKA.py import brave_backup.bin --overwrite

# Import login cookies
python AURKA.py import-cookies cookies.json --browser brave

# Open browser and enjoy!
```

## 📖 Commands Reference

### List Detected Browsers
```bash
python AURKA.py list
```

### Export Browser Data (Windows)
```bash
python AURKA.py export --only brave --archive backup.bin

# With encryption
python AURKA.py export --only brave --archive backup.bin --passphrase "your-password"

# Export all browsers
python AURKA.py export --archive backup.bin
```

### Import Browser Data (Linux)
```bash
python AURKA.py import backup.bin --overwrite

# With passphrase
python AURKA.py import backup.bin --passphrase "your-password" --overwrite
```

### Import Cookies from Extension Export
```bash
# Import all cookies
python AURKA.py import-cookies cookies.json --browser brave

# Import only specific domains
python AURKA.py import-cookies cookies.json --browser brave --filter "google.com,youtube.com"

# Import to different browser
python AURKA.py import-cookies cookies.json --browser chrome
```

### Verify Backup Integrity
```bash
python AURKA.py verify backup.bin
```

## ⚠️ Known Limitations

### App-Bound Encryption (v20)
Chrome/Brave 127+ uses App-Bound encryption for sensitive cookies. AURKA can export ~30% of cookies directly, but login cookies require the Cookie-Editor extension workaround.

### Session Validation
Some security-focused sites validate sessions server-side:
- **Google/YouTube/Gmail** - Validates device fingerprint
- **ChatGPT/OpenAI** - Validates session origin
- **Banking sites** - Strict session validation
- **TryHackMe/Security sites** - Extra validation

These sites will require a fresh login on Linux. Your saved passwords are migrated, so it's just a few clicks!

### Sites That Usually Work
- Amazon, Flipkart, eBay
- GitHub, GitLab
- Reddit, Twitter/X
- Udemy, Coursera
- Most forums and blogs

## 🔧 Requirements

- Python 3.8+
- `cryptography` - For encryption/decryption
- `psutil` - For browser process detection

```bash
pip install cryptography psutil
```

## 🏗️ How It Works

1. **Export Phase (Windows)**
   - Reads browser profile data from `%LOCALAPPDATA%`
   - Decrypts passwords using Windows DPAPI
   - Decrypts cookies (v10 encryption only)
   - Packages everything into an encrypted archive

2. **Cookie Export (Windows)**
   - Cookie-Editor extension reads cookies from browser memory
   - Exports as plain JSON (bypasses v20 encryption)

3. **Import Phase (Linux)**
   - Extracts archive to `~/.config/BraveSoftware/`
   - Creates password/cookie JSON backups
   - Injects cookies into browser database (unencrypted)
   - Browser encrypts them on next write

## 📁 Project Structure

```
aurka/
├── AURKA.py           # Main tool
├── requirements.txt   # Python dependencies
├── README.md          # This file
└── LICENSE            # MIT License
```

## 🤝 Contributing

Contributions welcome! Areas that need help:
- Firefox full support
- macOS support
- More browser support (Opera, Vivaldi)
- GUI interface

## 📄 License

MIT License - see [LICENSE](LICENSE)

## 🙏 Acknowledgments

- Created to solve the real pain of migrating from Windows to Linux
- Inspired by the frustration of losing all browser sessions during OS migration

---

**⭐ Star this repo if it helped you migrate to Linux!**
