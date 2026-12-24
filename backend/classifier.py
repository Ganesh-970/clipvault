"""Smart classification and metadata extraction for copied content."""

from __future__ import annotations

import json
import re
from typing import Optional

URL_RE = re.compile(r"^(?:https?|ftp)://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
RGB_COLOR_RE = re.compile(
    r"^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)$",
    re.IGNORECASE,
)

CODE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("python", re.compile(r"(?:^|\n)\s*(?:def\s+\w+\s*\(|class\s+\w+|import\s+\w+|from\s+[\w.]+\s+import\s+|if\s+__name__\s*==|print\s*\()", re.MULTILINE)),
    ("javascript", re.compile(r"(?:^|\n)\s*(?:const|let|var)\s+\w+\s*=|function\s+\w*\s*\(|=>\s*\{|console\.log\(|export\s+(?:default|const|function)|require\(['\"]", re.MULTILINE)),
    ("typescript", re.compile(r"(?:interface\s+\w+\s*\{|type\s+\w+\s*=|:\s*(?:string|number|boolean|any|void|Promise<))", re.MULTILINE)),
    ("sql", re.compile(r"\b(?:SELECT\s+.+\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE)\b", re.IGNORECASE | re.DOTALL)),
    ("html", re.compile(r"<!DOCTYPE\s+html>|<(?:html|head|body|div|span|section|script|style|button|form)\b[^>]*>", re.IGNORECASE)),
    ("css", re.compile(r"(?:^|\n)\s*[.#@]?[\w\-]+\s*\{[^}]*:[^}]+;\s*\}", re.MULTILINE)),
    ("powershell", re.compile(r"\b(?:Get-|Set-|New-|Remove-|Write-Host|Invoke-|\$env:|\$LASTEXITCODE)\w*", re.IGNORECASE)),
    ("bash", re.compile(r"(?:^#!/bin/(?:ba)?sh|\b(?:sudo|apt-get|chmod|grep|awk|sed|curl|export\s+\w+=)\b)", re.MULTILINE)),
    ("java", re.compile(r"\b(?:public|private|protected)\s+(?:static\s+)?(?:class|void|int|String)\b|System\.out\.println")),
    ("csharp", re.compile(r"\b(?:using\s+System|namespace\s+\w+|Console\.WriteLine|public\s+async\s+Task)\b")),
    ("cpp", re.compile(r"#include\s*<[\w./]+>|std::|int\s+main\s*\(")),
    ("yaml", re.compile(r"(?:^|\n)[\w\-]+:\s*(?:\n\s+-\s+|\n\s+[\w\-]+:)", re.MULTILINE)),
]


def detect_text_category(text: str) -> tuple[str, Optional[str]]:
    """Return (category, language_hint) for a copied text snippet."""
    stripped = text.strip()
    if not stripped:
        return "text", None

    if len(stripped) < 2048 and "\n" not in stripped:
        if URL_RE.match(stripped):
            return "url", None
        if EMAIL_RE.match(stripped):
            return "email", None
        if HEX_COLOR_RE.match(stripped) or RGB_COLOR_RE.match(stripped):
            return "color", "color"

    # Detect JSON objects/arrays
    if (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    ):
        try:
            json.loads(stripped)
            return "json", "json"
        except (ValueError, TypeError):
            pass

    # Detect code only when strong structural cues exist
    lines = stripped.splitlines()
    code_score = 0
    matched_lang: Optional[str] = None
    for lang, pat in CODE_PATTERNS:
        if pat.search(stripped):
            code_score += 2
            if matched_lang is None:
                matched_lang = lang

    if len(lines) >= 2:
        indented_lines = sum(1 for ln in lines if ln.startswith(("  ", "\t")))
        symbol_lines = sum(1 for ln in lines if any(ch in ln for ch in ("{", "}", ";", "=>", "==")))
        if indented_lines >= 1 and symbol_lines >= 1:
            code_score += 1
        if symbol_lines >= 2:
            code_score += 1

    if code_score >= 2:
        return "code", matched_lang or "code"

    return "text", None


def make_auto_title(item_type: str, category: str, content: str, file_names: Optional[list[str]] = None) -> str:
    """Create a concise human-readable title for a clipboard entry."""
    if item_type == "image":
        return "Copied Image"
    if item_type == "files":
        names = file_names or []
        if len(names) == 1:
            return names[0]
        if len(names) > 1:
            return f"{names[0]} (+{len(names) - 1} more)"
        return "Copied Files"

    first_line = ""
    for line in content.splitlines():
        candidate = line.strip()
        if candidate:
            first_line = candidate
            break
    if not first_line:
        return "Empty Text"
    if len(first_line) > 80:
        return first_line[:77].rstrip() + "..."
    return first_line


def friendly_app_name(exe_name: str, window_title: str = "") -> str:
    """Map Windows executable names to clean display names."""
    if not exe_name:
        return "Windows"
    lower = exe_name.lower()
    mapping = {
        "chrome.exe": "Chrome",
        "msedge.exe": "Edge",
        "firefox.exe": "Firefox",
        "brave.exe": "Brave",
        "opera.exe": "Opera",
        "code.exe": "VS Code",
        "cursor.exe": "Cursor",
        "devenv.exe": "Visual Studio",
        "pycharm64.exe": "PyCharm",
        "explorer.exe": "File Explorer",
        "notepad.exe": "Notepad",
        "notepad++.exe": "Notepad++",
        "windowsterminal.exe": "Terminal",
        "powershell.exe": "PowerShell",
        "pwsh.exe": "PowerShell",
        "cmd.exe": "Command Prompt",
        "snippingtool.exe": "Snipping Tool",
        "screenclippinghost.exe": "Snip & Sketch",
        "winword.exe": "Word",
        "excel.exe": "Excel",
        "powerpnt.exe": "PowerPoint",
        "onenote.exe": "OneNote",
        "outlook.exe": "Outlook",
        "teams.exe": "Teams",
        "ms-teams.exe": "Teams",
        "slack.exe": "Slack",
        "discord.exe": "Discord",
        "telegram.exe": "Telegram",
        "whatsapp.exe": "WhatsApp",
        "spotify.exe": "Spotify",
        "figma.exe": "Figma",
        "mspaint.exe": "Paint",
        "photoshop.exe": "Photoshop",
        "obsidian.exe": "Obsidian",
        "notion.exe": "Notion",
    }
    if lower in mapping:
        return mapping[lower]
    if lower.endswith(".exe"):
        return exe_name[:-4].replace("_", " ").replace("-", " ").title()
    return exe_name
