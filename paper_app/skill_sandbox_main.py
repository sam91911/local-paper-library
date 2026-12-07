"""In-container entrypoint for the server's rootless code-skill sandbox."""

import base64
import ctypes
import errno
import json
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from threading import Thread

ROOT = Path("/skill")
OUTPUT = Path("/outputs")
WORK = Path("/tmp/work")
LOG_CAP = 64 * 1024
FILE_CAP = 128
PR_SET_DUMPABLE = 4


def unpack(kind, max_bytes):
    bundle = ROOT / "bundle"
    if kind == "executable":
        shutil.copyfile(bundle, WORK / "bundle")
        (WORK / "bundle").chmod(0o700)
        return
    archive = zipfile.ZipFile(bundle) if kind == "zip" else tarfile.open(bundle, mode="r:*")
    written = 0
    with archive:
        entries = archive.infolist() if kind == "zip" else archive
        for index, entry in enumerate(entries):
            if index >= 2048:
                raise ValueError("Too many bundle entries.")
            if kind == "zip":
                name, size, directory = entry.filename, entry.file_size, entry.is_dir()
                regular = stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
            else:
                name, size, directory, regular = entry.name, entry.size, entry.isdir(), entry.isfile()
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or not (regular or directory):
                raise ValueError("Bundle entries must be relative regular files or directories.")
            target = WORK / path
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            written += size
            if written > max_bytes:
                raise ValueError("Expanded bundle exceeds temporary storage.")
            target.parent.mkdir(parents=True, exist_ok=True)
            content = archive.open(entry) if kind == "zip" else archive.extractfile(entry)
            with content, target.open("xb") as dest:
                shutil.copyfileobj(content, dest, length=65536)
            target.chmod(0o700)


def run_child(argv):
    streams = {}

    def drain(name, stream):
        data, truncated = bytearray(), False
        with stream:
            while chunk := stream.read(8192):
                room = LOG_CAP - len(data)
                truncated |= len(chunk) > room
                data.extend(chunk[:room])
        streams[name] = data.decode("utf-8", "replace")
        streams[name + "_truncated"] = truncated

    with (ROOT / "input.json").open("rb") as source:
        child = subprocess.Popen(argv, cwd=WORK, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp",
                                      "SKILL_OUTPUT_DIR": str(OUTPUT), "SKILL_INPUT": str(ROOT / "input.json")})
        readers = [Thread(target=drain, args=(name, getattr(child, name)), daemon=True)
                   for name in ("stdout", "stderr")]
        for reader in readers:
            reader.start()
        streams["exit_code"] = child.wait()
        for reader in readers:
            reader.join()
    return streams


def outputs(max_bytes):
    files, size = [], 0
    space = os.statvfs(OUTPUT)
    truncated = space.f_bavail == 0 or space.f_favail == 0
    with os.scandir(OUTPUT) as entries:
        for index, entry in enumerate(entries):
            if index >= FILE_CAP:
                truncated = True
                break
            if not entry.is_file(follow_symlinks=False):
                truncated = True
                continue
            try:
                fd = os.open(entry.path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
            except OSError:
                truncated = True
                continue
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    truncated = True
                    continue
                chunk = stream.read(max_bytes - size + 1)
            if len(chunk) > max_bytes - size:
                truncated = True
                chunk = chunk[:max_bytes - size]
            size += len(chunk)
            files.append({"name": entry.name, "base64": base64.b64encode(chunk).decode("ascii")})
    return {"files": files, "output_truncated": truncated}


def main():
    manifest = json.loads((ROOT / "manifest.json").read_text())
    limits = manifest["limits"]
    result = {"exit_code": 1}
    try:
        if ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            raise OSError("Could not protect sandbox supervisor file descriptors.")
        WORK.mkdir()
        unpack(manifest["format"], limits["tmp_mib"] * 1024 * 1024)
        result = run_child(manifest["entrypoint"])
        truncated = result["exit_code"] != 0 and "No space left on device" in result.get("stderr", "")
        result.update(outputs(limits["output_mib"] * 1024 * 1024))
        result["output_truncated"] |= truncated
    except (ValueError, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        result["error"] = str(error)[:2048]
        result["output_truncated"] = getattr(error, "errno", None) == errno.ENOSPC
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
