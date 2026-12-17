#!/bin/bash
# Build into an adjacent, private Lantern directory. No admin rights needed.
set -euo pipefail
umask 077
cd -P -- "$(dirname -- "$0")"
base=$PWD
src="$base/src"
dest="$base/Lantern"
with_guides=0
with_large=0
fail() { printf 'Lantern: %s\n' "$*" >&2; exit 1; }

for option in "$@"; do
    case "$option" in
      --with-guides) with_guides=1 ;;
      --9b) with_large=1 ;;
      *) fail 'Usage: bash build.sh [--with-guides] [--9b]' ;;
    esac
done
[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || fail 'Use a native Apple Silicon terminal.'
major=$(sw_vers -productVersion | cut -d. -f1)
[ "$major" -ge 15 ] || fail 'This build requires macOS 15 or newer.'
[ ! -e "$dest" ] && [ ! -L "$dest" ] || fail 'Lantern already exists. Use a fresh source directory. No existing data was changed.'
xcrun --find swiftc >/dev/null || fail 'Install Apple Command Line Tools first. See README.md.'
files=(usage.py personal.py actions.py context.py inference.py lantern.py runner.py webtools.py permissions.json)
for f in Lantern.swift Info.plist Lantern.icns ui.html model-tree.json model-9b.json "${files[@]}"; do
    [ -f "$src/$f" ] && [ ! -L "$src/$f" ] || fail "Missing or linked source file: src/$f"
done
[ -f requirements.txt ] || fail 'Missing requirements.txt.'
plutil -lint "$src/Info.plist"
tmp=$(mktemp -d "$base/.lantern-build.XXXXXXXX")
# Only remove the temporary directory created by this run. Keep partial model downloads.
cleanup() { if [ -n "$tmp" ] && [ -d "$tmp" ]; then /bin/rm -rf -- "$tmp"; fi; }
trap cleanup EXIT
kit="$tmp/Lantern"
app="$kit/Lantern.app"
engine="$kit/Engine"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$engine/Model" "$engine/packages" "$kit/Projects/References"
cp "$src/Info.plist" "$app/Contents/"
cp "$src/ui.html" "$src/Lantern.icns" "$app/Contents/Resources/"
cp "$src/Lantern.swift" "$engine/"
for f in "${files[@]}"; do cp "$src/$f" "$engine/"; done

echo '1/4  Building the native Mac app'
xcrun swiftc -target arm64-apple-macosx15.0 -O -framework WebKit -framework AppKit \
    -module-cache-path "$tmp/swiftcache" "$engine/Lantern.swift" -o "$app/Contents/MacOS/Lantern"
codesign --force --sign - --timestamp=none "$app"
codesign --verify --strict "$app"

echo '2/4  Preparing a private Python runtime'
# Never package a user's existing interpreter, site-packages, shell links or project environment.
# Use a temporary, hash-checked copy of uv. No Homebrew, shell changes or sudo.
archive="$tmp/uv.tar.gz"
/usr/bin/curl -q -fsSL --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 25 --max-time 600 \
    --output "$archive" 'https://github.com/astral-sh/uv/releases/download/0.11.17/uv-aarch64-apple-darwin.tar.gz'
actual=$(/usr/bin/shasum -a 256 "$archive" | cut -d' ' -f1)
[ "$actual" = '2a162f6b90ff3691a2f9cae1622e066a3ce592e110f66670cdcc841324b28226' ] || fail 'uv archive checksum mismatch.'
/usr/bin/tar -xzf "$archive" -C "$tmp" uv-aarch64-apple-darwin/uv
uv="$tmp/uv-aarch64-apple-darwin/uv"
export UV_PYTHON_INSTALL_DIR="$tmp/interpreters"
"$uv" python install --no-config --no-bin --install-dir "$UV_PYTHON_INSTALL_DIR" cpython-3.12.13
cpy=$("$uv" python find --no-config --no-project --no-python-downloads --managed-python --resolve-links cpython-3.12.13)
"$cpy" -IB - "$UV_PYTHON_INSTALL_DIR" "$engine" <<'PY'
from pathlib import Path
import os, shutil, sys
src = Path(sys.executable).resolve().parent.parent
if not src.is_relative_to(Path(sys.argv[1]).resolve()) or sys.version_info[:3] != (3, 12, 13):
    raise SystemExit("The requested private Python runtime was not found.")
for path in src.rglob("*"):
    if path.is_symlink() and (os.path.isabs(os.readlink(path)) or not path.resolve().is_relative_to(src)):
        raise SystemExit(f"Python link points outside the runtime: {path.name}")
shutil.copytree(src, Path(sys.argv[2])/"python", symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
PY

echo '3/4  Installing pinned Apple Silicon wheels'
python="$engine/python/bin/python3.12"
"$uv" pip install --no-config --no-python-downloads --python "$python" \
    --target "$engine/packages" --only-binary :all: --require-hashes \
    --link-mode copy -r "$base/requirements.txt"
# Console wrappers refer to the temporary staging path. Lantern imports packages directly.
if [ -d "$engine/packages/bin" ]; then mv "$engine/packages/bin" "$tmp/unused-command-wrappers"; fi

echo '4/4  Downloading and verifying model files'
"$python" -IB - "$src/model-tree.json" "$kit" "$base/.lantern-downloads" "$with_guides" "$with_large" <<'PY'
from pathlib import Path
import hashlib, json, os, re, subprocess, sys

manifest, kit, cache = map(Path, sys.argv[1:4])
engine = kit/"Engine"
if cache.is_symlink():
    raise SystemExit("Refusing a linked download directory.")
cache.mkdir(exist_ok=True)
if cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o022:
    raise SystemExit("Use a private download directory.")
for path in engine.rglob("*"):
    if path.is_symlink() and (os.path.isabs(os.readlink(path)) or not path.resolve().is_relative_to(engine)):
        raise SystemExit(f"External runtime link: {path.name}")
for path in engine.glob("*.py"):
    compile(path.read_bytes(), path.name, "exec")
json.loads((engine/"permissions.json").read_text())
sys.path.insert(0, str(engine/"packages"))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HOME=str(kit.parent/"hf-cache"), HF_HUB_DISABLE_TELEMETRY="1")
import mlx.core, mlx_lm, pypdf

def fetch(url, target, resume=False):
    cmd = ["/usr/bin/curl", "-q", "-fSL", "--proto", "=https", "--proto-redir", "=https",
           "--retry", "3", "--connect-timeout", "25", "--max-time", "7200", "--progress-bar"]
    if resume:
        cmd.extend(["-C", "-"])
    subprocess.run([*cmd, "--output", str(target), url], check=True)

def digest(path, algorithm, prefix=b""):
    h = hashlib.new(algorithm)
    h.update(prefix)
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1024*1024), b""):
            h.update(part)
    return h.hexdigest()

models=[("4B","0e7ffd5c629ef7719d4cbc04069232580bfa9d9c",manifest,"Model",{"model.safetensors"})]
if sys.argv[5]=="1":
    models.append(("9B","8b2b98c00a6b4d291155e4890773ca8f769aee53",manifest.with_name("model-9b.json"),
                   "Model9B",{"model-00001-of-00002.safetensors","model-00002-of-00002.safetensors"}))
verified=[]
for label,revision,source,folder,weights in models:
    base=f"https://huggingface.co/mlx-community/Qwen3.5-{label}-4bit/resolve/{revision}/"
    target=engine/folder
    target.mkdir(exist_ok=True)
    items=json.loads(source.read_text())
    required=weights | {"config.json","chat_template.jinja","tokenizer.json","tokenizer_config.json","model.safetensors.index.json"}
    if not required.issubset({x["path"] for x in items}):
        raise SystemExit("Incomplete model manifest.")
    for entry in sorted(items,key=lambda item:-item["size"]):
        name, size = entry["path"], entry["size"]
        if name.startswith("."):continue
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", name):
            raise SystemExit("Invalid model filename.")
        part = cache/(label+"-"+name+".part")
        if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink != 1)):
            raise SystemExit(f"Unexpected download target for {name}.")
        print(f"Checking {label} {name}",flush=True)
        if not part.exists() or part.stat().st_size < size:
            fetch(base+name,part,resume=True)
        if "lfs" in entry:
            valid=digest(part,"sha256")==entry["lfs"]["oid"]
        else:
            valid=digest(part,"sha1",f"blob {size}\0".encode())==entry["oid"]
        if not valid or part.stat().st_size!=size:
            raise SystemExit(f"Hash or size mismatch. Remove {part} and retry.")
        verified.append((part,target/name))

if sys.argv[4] == "1":
    guides = [
        ("Hazard guides", "2025-02/fema_full-suite-hazard-info-sheets.pdf", "079108e88643fcc37bbcb4e46ce4aa1336b0f59acb4847c271c0ce930f0c79c2"),
        ("Power outages", "2024-08/ready.gov_power-outage_info-sheet.pdf", "d98a6ca01ba91c8b5a6d4772ce46dec7ecc8481eab5778373b5d1b54e49f4697"),
        ("Emergency supplies", "2021-02/ready_checklist.pdf", "375f8acfeec361ecf2ee2e032178bd112ad3001035ccf5fd4e848aa9440f939c"),
        ("Family communication card", "2025-06/family-communication-plan_fillable-card.pdf", "9573270bafce5291d9baa98ba8a0490415e118c1fea3f9a70a7cb259ca121d60"),
    ]
    for title, filename, expected in guides:
        part = kit.parent/(title+".part")
        try:
            fetch("https://www.ready.gov/sites/default/files/"+filename, part)
            if digest(part,"sha256") != expected:
                raise ValueError("the published PDF has changed")
            part.rename(kit/"Projects"/"References"/("FEMA - "+title+".pdf"))
        except (subprocess.CalledProcessError, OSError, ValueError) as err:
            print(f"Skipped optional guide {title}: {err}", file=sys.stderr)
for part, dst in verified:
    part.rename(dst)
try:
    cache.rmdir()
except OSError:
    pass
PY
[ ! -e "$dest" ] && [ ! -L "$dest" ] || fail 'Destination appeared while building. Stopping.'
mv "$kit" "$dest"
printf '\nBuilt %s/Lantern.app\nKeep Engine and Projects next to the app. Open it yourself when ready.\n' "$dest"
