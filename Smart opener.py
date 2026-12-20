import difflib
import os
import re
import subprocess

APP_MAP = {
    "chrome": (["chrome", "google chrome", "browser"], "start chrome"),
    "vscode": (["vs code", "vscode", "visual studio code"], "code"),
    "notepad": (["notepad", "note pad"], "notepad"),
    "calculator": (["calculator", "calc"], "calc"),
}

FILLER_WORDS = {"open", "launch", "start", "please", "the", "app"}

def _clean(text: str) -> str:
    text = re.sub(r"[^a-z0-9\s]", "", text.lower())
    words = [w for w in text.split() if w not in FILLER_WORDS]
    return " ".join(words).strip()

def open_app(spoken_text: str) -> str:
    cleaned = _clean(spoken_text)
    print(f"[smart_opener] raw='{spoken_text}' | cleaned='{cleaned}'")

    all_aliases = {
        alias: (app_name, cmd)
        for app_name, (aliases, cmd) in APP_MAP.items()
        for alias in aliases
    }

    # 1. Exact match
    if cleaned in all_aliases:
        app_name, cmd = all_aliases[cleaned]
        _run(cmd)
        return f"Opening {app_name}."

    # 2. Whole-word match (avoids matching inside other words)
    for alias, (app_name, cmd) in all_aliases.items():
        if re.search(rf"\b{re.escape(alias)}\b", cleaned):
            _run(cmd)
            return f"Opening {app_name}."

    # 3. Strict fuzzy match (0.82 prevents random wrong apps)
    matches = difflib.get_close_matches(cleaned, all_aliases.keys(), n=1, cutoff=0.82)
    if matches:
        app_name, cmd = all_aliases[matches[0]]
        _run(cmd)
        return f"Opening {app_name}."

    return f"I heard '{cleaned}', but I'm not sure which app that is."

def _run(cmd: str):
    print(f"[smart_opener] running: {cmd}")
    subprocess.Popen(cmd, shell=True)
