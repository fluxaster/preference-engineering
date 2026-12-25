"""Check or package the program. Only named files are read: user data never enters a package.

pack.py --verify           compare the files with SHA256SUMS.txt
pack.py --seal             rewrite SHA256SUMS.txt after a change
pack.py --release <name>   seal, then write both packages to dist/
pack.py <new.zip>          package the skill alone
"""
from hashlib import sha256
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
FILES = """SKILL.md
references/study.md
references/daily.md
scripts/judge.py
scripts/pack.py
scripts/judgment/__init__.py
scripts/judgment/adapters.py
scripts/judgment/db.py
scripts/judgment/delivery.py
scripts/judgment/hook_entry.py
scripts/judgment/hosts.py
scripts/judgment/local_decision.py
scripts/judgment/material.py
scripts/judgment/native.py
scripts/judgment/reading.py
scripts/judgment/research.py
scripts/judgment/scan.py
scripts/judgment/schedule.py""".splitlines()
KIT = ("README.md", "AGENT_BOOTSTRAP.md", "USER_GUIDE.md", "LICENSE", ".gitignore", ".gitattributes", "assets/icon.svg", "assets/icon.png", "assets/architecture.svg", "assets/author-card.svg")
MANIFEST = ROOT / "SHA256SUMS.txt"


def content(path):
    """Line endings do not count: Git changes them on Windows."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def sums():
    return "".join(f"{sha256(content(ROOT / name)).hexdigest()}  {name}\n" for name in FILES).encode()


def write(dest, files):
    if Path(dest).suffix != ".zip":
        raise SystemExit("specify a new .zip")
    with zipfile.ZipFile(dest, "x") as z:
        for name, data in files.items():
            z.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    print(dest)


def skill():
    return {"personal-judgment/" + name: content(ROOT / name) for name in (*FILES, MANIFEST.name)}


def main():
    task = sys.argv[1] if len(sys.argv) > 1 else "--verify"
    if task == "--verify":
        if sums() != content(MANIFEST):
            raise SystemExit("有文件和发布时不一样：可能改过，也可能没下载完整")
        return print("Verified", len(FILES), "files")
    MANIFEST.write_bytes(sums())
    if task == "--seal":
        return print("Sealed", len(FILES), "files")
    if task == "--release":
        name, repo = sys.argv[2], ROOT.parent
        (repo / "dist").mkdir(exist_ok=True)
        write(repo / f"dist/personal-judgment_{name}.zip", skill())
        folder = f"preference-engineering-kit_{name}/"
        kit = {**{n: content(repo / n) for n in KIT}, **skill()}
        return write(repo / f"dist/preference-engineering-kit_{name}.zip", {folder + n: d for n, d in kit.items()})
    write(task, skill())


if __name__ == "__main__":
    main()
