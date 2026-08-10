from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".md", ".json", ".toml", ".txt"}


def test_tracked_source_has_no_local_machine_or_private_model_configuration():
    local_repo_token = "D:" + "/litho"
    local_repo_windows_token = "D:" + "\\litho"
    user_token = "LY" + "group"
    desktop_token = "Desktop/" + "optimize-loop"
    private_model_token = "cc" + "vim"
    forbidden = (
        local_repo_token,
        local_repo_windows_token,
        user_token,
        desktop_token,
        private_model_token,
    )
    findings = []
    for top in ("orchestration", "domain_adapters", "docs", "tests", "policies", "schemas"):
        for path in (ROOT / top).rglob("*"):
            if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            if path == Path(__file__):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for token in forbidden:
                if token.lower() in text:
                    findings.append(f"{path.relative_to(ROOT)}: {token}")
    assert not findings, "local-only configuration found:\n" + "\n".join(findings)
