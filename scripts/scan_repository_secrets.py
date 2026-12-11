"""Small deterministic credential scan used alongside platform CI review."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess


REPOSITORY = Path(__file__).resolve().parents[1]
PATTERNS = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "aws_access_key": re.compile(rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    "github_token": re.compile(rb"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "openai_key": re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}\b"),
    "jwt": re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
}
TEXT_SUFFIXES = {
    ".cfg", ".conf", ".css", ".csv", ".dockerignore", ".env", ".example",
    ".html", ".ini", ".java", ".js", ".json", ".md", ".properties", ".py",
    ".sh", ".toml", ".ts", ".txt", ".vue", ".yaml", ".yml",
}


def repository_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPOSITORY,
        check=True,
        stdout=subprocess.PIPE,
    )
    return [REPOSITORY / raw.decode("utf-8", errors="surrogateescape") for raw in result.stdout.split(b"\0") if raw]


def scan() -> list[str]:
    findings: list[str] = []
    for path in repository_files():
        if not path.is_file() or (path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {"Dockerfile", ".dockerignore"}):
            continue
        if path.stat().st_size > 5 * 1024 * 1024:
            continue
        data = path.read_bytes()
        for name, pattern in PATTERNS.items():
            if pattern.search(data):
                findings.append(f"{path.relative_to(REPOSITORY)}:{name}")
    return findings


def main() -> int:
    findings = scan()
    if findings:
        print("SECRET_SCAN_GATE=FAIL")
        for finding in findings:
            print(finding)
        return 1
    print("SECRET_SCAN_GATE=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
