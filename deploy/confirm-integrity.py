"""Confirm only reviewed release files in the monitor's pinned baseline."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from monitor.host_ids import atomic, cipher_file, encode, files_snapshot, targets

project = Path(__file__).resolve().parents[1]
def git(*args):
    return subprocess.check_output(["git", "-C", str(project), *args])

revision = git("rev-parse", "HEAD").decode().strip()
remote = git("ls-remote", "https://github.com/qruruu/max_bot_foto.git", "refs/heads/main").decode().split()
if not remote or remote[0] != revision:
    sys.exit("GitHub main differs from this release; integrity baseline retained")

cfg = json.loads(Path("/etc/metka-monitor/config.json").read_text())
if Path(cfg["metka_project"]).resolve() != project:
    sys.exit("Unexpected monitor project")
paths = targets(project)
sources = {key: "backend/app/" + key.split(":", 1)[1] for key in paths if key.startswith("app_code:")}
for site in ("max-foto-stroydvor.ru", "metka.yunorit.ru", "yunorit.ru"):
    sources["web_site:" + site] = "deploy/nginx/" + site
observed = files_snapshot({key: paths[key] for key in sources})
cipher = cipher_file(cfg["key_file"])
baseline = Path(cfg["state_dir"]) / "ids-baseline.bin"
old = baseline.read_bytes()
snapshot = json.loads(cipher.decrypt(old))
for key, source in sources.items():
    expected = hashlib.sha256(git("show", revision + ":" + source)).hexdigest()
    row = observed[key]
    previous = snapshot["files"].get(key)
    metadata = {k: v for k, v in row.items() if k != "sha"}
    required = ({k: v for k, v in previous.items() if k != "sha"} if previous else
                dict(exists=True, uid=0, gid=0, mode=0o644, regular=True, unsafe=False))
    if row.get("unsafe") or row.get("sha") != expected or metadata != required:
        sys.exit("Integrity mismatch: " + key)
    snapshot["files"][key] = row
if baseline.read_bytes() != old:
    sys.exit("Baseline changed during verification")
atomic(baseline, cipher.encrypt(encode(snapshot)))
print("Release files verified against GitHub", revision)
