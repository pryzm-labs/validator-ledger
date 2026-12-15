"""Check Git-visible working files AND indexed blobs for common private material."""
import hashlib
import re
import subprocess
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", *args])


def ignored(path):
    result = subprocess.run(["git", "check-ignore", "-q", "--no-index", "--", path])
    if result.returncode not in (0, 1):
        raise SystemExit("git check-ignore failed")
    return result.returncode == 0


# The only allowed .env.example: each optional key with an empty value.
ENV_TEMPLATE = b"".join(name + b"=\n" for name in (b"SVT_API_KEY", b"BIRDEYE_API_KEY"))


def inspect_body(label, data):
    if Path(label.removeprefix("index entry ")).name == ".env.example" and data != ENV_TEMPLATE:
        raise SystemExit("Environment example must contain only the empty placeholders")
    if hashlib.sha256(data).hexdigest() == "33b268a498d7417b0f5a6c7260e12d46994171ab77ec5b1dac92fe2308d26829":
        raise SystemExit(f"Unredacted original brief must stay outside Git: {label}")
    patterns = [
        rb"""(?im)["']?(?:SVT_API_KEY|BIRD_?EYE_API_KEY|x-api-key)["']?\s*[:=]\s*(?![A-Z_]+=)["']?[^\s"'`{},#]{3,}""",
        rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
        rb"(?i)[?&](?:api[_-]?key|access_token|auth_token)=[^\s&<>]{8,}",
        rb"""(?i)authorization["']?\s*:\s*["']?(?:bearer|basic)\s+[A-Za-z0-9./_+=-]{8,}""",
        rb"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",
        rb"(?i)(?:mnemonic|seed phrase)\s*[:=]\s*[\"']?(?:[a-z]{3,8} ){11}[a-z]{3,8}\b",
        rb"\[(?:\s*\d{1,3}\s*,){63}\s*\d{1,3}\s*\]",
    ]
    if b"\0" in data or any(re.search(expr, data) for expr in patterns):
        raise SystemExit(f"Review possible private material in {label}")


def main():
    for path in ["private/case.toml", "receipts/hosting.pdf", "wallets.json", ".env", ".env.local", "tests/.env.test",
                 "docs/example-invoice.md", "scripts/raw.body", "ledger.sqlite", "report.html"]:
        if not ignored(path):
            raise SystemExit("Unexpected Git exposure for synthetic case path: " + path)
    names = git("ls-files", "-co", "--exclude-standard", "-z").decode().split("\0")
    for name in sorted(set(filter(None, names))):
        if (Path(name).name.startswith(".env.") and name != ".env.example") or Path(name).name == ".env":
            raise SystemExit("Secret environment file in Git index")
        if ignored(name):
            raise SystemExit("Ignored file present in Git index: " + name)
        file = Path(name)
        if file.is_symlink():
            raise SystemExit("Review symlink: " + name)
        if file.is_file():
            inspect_body(name, file.read_bytes())
    # Check what a commit would contain even if a working copy was later redacted.
    entries = git("ls-files", "-s", "-z").decode().split("\0")
    for entry in filter(None, entries):
        metadata, name = entry.split("\t", 1)
        mode, oid, stage = metadata.split()
        if mode not in {"100644", "100755"} or stage != "0":
            raise SystemExit("Review non-regular or conflicted index entry: " + name)
        inspect_body("index entry " + name, git("cat-file", "blob", oid))
    print("Private sample paths ignored; Git-visible files and staged blobs passed content checks.")


if __name__ == "__main__":
    main()
