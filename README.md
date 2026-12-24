<p align="center">
  <img src="assets/clipvault-logo.png" alt="ClipVault Logo" width="128" />
</p>

<h1 align="center">ClipVault 2.0 — Privacy-First Windows Clipboard Manager</h1>

<p align="center">
  Local-first, permanent Windows clipboard vault with smart classification, FTS5 search, optional Tesseract OCR, optional local Ollama AI, AES-256-GCM encryption, backups, and a Dark/Light Liquid Glass UI.
</p>

---

## Highlights

- **Smart Clipboard Management**
  - Favorites, Pin/Unpin, Tags, Custom Collections, Inline Content Editing
  - Multi-select mode with bulk Pin, Favorite, Move to Collection, and Delete
  - Right-click context menu on every clip card
  - SHA-256 duplicate merging with usage counter (`×N`)
  - Sorting: Newest, Oldest, Most Used, Favorites First, Pinned First, Largest
- **Advanced Search (`Ctrl+K`)**
  - Instant **SQLite FTS5** search across text, code, OCR text, filenames, URLs, notes, tags, and collections
  - Filters for content type, collection, tag, favorites, pinned, sensitive, and date range (`Today`, `7d`, `30d`, `90d`)
  - Live match highlighting (`<mark>`) and keyboard card navigation (`↑/↓/←/→`, `Enter`, `C`, `F`, `P`, `Delete`)
- **Content Intelligence (Zero Auto-Execution)**
  - Auto-detects plain text, source code (12 languages), JSON, URLs, emails, phone numbers, hex/RGB colors, images, screenshots, file paths, and Explorer file/folder sets (`CF_HDROP`)
  - Safe token-based code syntax highlighting, JSON pretty-print / minify, static URL metadata previews (never auto-opened or fetched), and cached image thumbnails
  - Dedicated **Copy** button on every card and **individual `Copy` button on every file/folder row**
- **Optional Local Image OCR (Tesseract)**
  - Runs asynchronously in a background worker thread using local Tesseract (`winget install UB-Mannheim.TesseractOCR`)
  - Saves extracted text as searchable metadata with one-click **Copy OCR Text**
  - Completely optional — gracefully reports unavailable status if Tesseract is not installed
- **Optional AI Assistant (Local Ollama First)**
  - Supports **Summarize**, **Explain**, **Rewrite**, **Fix Grammar**, **Translate**, **Bullet Points**, and **Extract Info**
  - Defaults strictly to local Ollama (`http://127.0.0.1:11434`) with cancellation, offline, loading, and error states
  - Never transmits clipboard data to non-localhost endpoints unless **Allow External AI** is enabled **and** you confirm explicit per-request consent
- **Privacy & Security**
  - **Private Mode** toggle stops saving any new copies immediately
  - **Excluded Applications** list (defaults include KeePass, KeePassXC, Bitwarden, 1Password, LastPass, Dashlane, Enpass, Proton Pass)
  - Sensitive-data detection & card masking for passwords, contextual OTP/2FA codes, API keys/tokens, JWTs, private keys, and Luhn-validated card numbers
  - Optional **AES-256-GCM** local vault encryption (`PBKDF2-HMAC-SHA256`, 200k iterations; passphrase kept only in RAM while unlocked)
  - Configurable auto-cleanup (default: `0` = permanent forever; respects pinned & favorite guards)
  - Explicit **Clear Unpinned** and typed-confirmation **Clear ALL Data**
  - Clipboard contents are **never** logged
  - *Transparency note:* Windows clipboard monitoring inspects `ExcludeClipboardContentFromMonitorProcessing`, process names, and text patterns; it **cannot** reliably detect every password field across all apps.
- **Database Reliability & Backups**
  - Versioned SQLite WAL migrations (`v1 → v2`) with automatic pre-migration `.db` backup preserving all v1 user data
  - Media and cached thumbnails stored outside SQLite under `%LOCALAPPDATA%\ClipVault\media\`
  - Consistent online **ZIP backup & restore** (SHA-256 verified manifest + pre-restore safety snapshot), `PRAGMA integrity_check`, and automatic quarantine/recovery if a DB file is ever corrupted
- **Cross-Device Sync Foundation (Future Android Companion)**
  - Modular foundation in `backend/sync/` (X25519 key pairing + SHA-256 fingerprints, AES-256-GCM envelope encryption, Hybrid Logical Clock LWW conflict resolution with tombstones, and persistent SQLite offline queue)
  - No fake sync UI or active network transfer until a real Android client is implemented — see [docs/SYNC_ARCHITECTURE.md](docs/SYNC_ARCHITECTURE.md)

---

## Download for Windows (No Python Needed)

1. Open the **[Releases](https://github.com/Ganesh-970/clipvault/releases)** page.
2. Download **`ClipVault.exe`**.
3. Double-click **`ClipVault.exe`** to launch ClipVault in a standalone desktop window.
   - *(If Windows SmartScreen warns on an unsigned executable, click **More info → Run anyway**.)*

## Run From Source (Windows)

```powershell
git clone https://github.com/Ganesh-970/clipvault.git
cd clipvault
pip install -r requirements.txt
python app.py
```

Or double-click **`Launch ClipVault.bat`**.  
To run silently at Windows startup, press `Win + R`, enter `shell:startup`, and add a shortcut to **`Launch Background.vbs`**.

---

## Keyboard Shortcuts

### Global Windows Hotkeys (Configurable in Settings → Shortcuts)
Standard Windows `Ctrl+C`, `Ctrl+V`, `Ctrl+X`, `Ctrl+A`, and `Ctrl+Z` are never overridden.

| Shortcut | Action |
|---|---|
| `Ctrl+Shift+V` | Open / focus ClipVault window |
| `Ctrl+Shift+F` | Open ClipVault & focus search |

### In-App Shortcuts
| Shortcut | Action |
|---|---|
| `Ctrl+K` | Focus search bar |
| `↑ / ↓ / ← / →` or `j / k` | Navigate clip cards |
| `Enter` | Open Inspector / Edit / OCR / AI |
| `C` | Copy focused clip |
| `F` | Toggle favorite |
| `P` | Toggle pin |
| `Delete` | Prompt permanent delete |
| `Esc` | Close modal, context menu, or exit multi-select |

---

## Architecture Overview

```text
clipvault/
├── app.py                     # Entry point, global hotkeys, Edge/Chrome app window
├── backend/
│   ├── config.py              # Windows paths (%LOCALAPPDATA%\ClipVault) & defaults
│   ├── migrations.py          # Versioned SQLite migrations (v1→v2), FTS5, recovery
│   ├── db.py                  # Permanent SQLite store, collections, search, retention
│   ├── backup.py              # Online SQLite ZIP backup/restore + checksum validation
│   ├── crypto.py              # Optional AES-256-GCM local encryption (PBKDF2)
│   ├── privacy.py             # Sensitive-data detection, masking, excluded apps
│   ├── classifier.py          # Smart type detection, JSON formatter, URL parser
│   ├── ocr.py                 # Optional local Tesseract OCR runner
│   ├── ai.py                  # Optional local Ollama client + consent & cancellation
│   ├── thumbnails.py          # Lazy bounded Pillow thumbnail cache
│   ├── hotkeys.py             # Win32 RegisterHotKey listener + conflict reporting
│   ├── win_clipboard.py       # 64-bit Win32 clipboard reader/writer (text/img/CF_HDROP)
│   ├── monitor.py             # Background capture daemon, private mode, async OCR queue
│   ├── server.py              # Localhost (127.0.0.1) REST API + SSE live stream
│   └── sync/                  # Future Android sync foundation (crypto, models, LWW, queue)
├── frontend/                  # Dark/Light Liquid Glass UI (HTML/CSS/JS)
├── docs/SYNC_ARCHITECTURE.md  # Cross-device sync design spec
└── tests/                     # 40 unit, migration, backup, privacy, API & live tests
```

## Troubleshooting

- **Copied text not showing:** Open the bottom-left **LIVE CAPTURE** card → click **Run Clipboard Self-Test**. Check that **Private Mode** is off, capture is not paused, and the source app is not in **Excluded Applications**.
- **OCR says unavailable:** Install Tesseract (`winget install UB-Mannheim.TesseractOCR`) or set the executable path in **Settings → OCR & AI**.
- **AI Assistant says offline:** Install and start [Ollama](https://ollama.com), then run `ollama pull llama3.2`.
- **Global hotkey conflict:** Open **Settings → Shortcuts** to see which shortcut conflicted and assign a different modifier combination.

## Build Your Own `ClipVault.exe`

```powershell
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --clean --onefile --noconsole --name ClipVault --icon "assets/clipvault.ico" --add-data "frontend;frontend" --add-data "assets;assets" --add-data "docs;docs" app.py
```

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
