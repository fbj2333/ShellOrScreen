#!/usr/bin/python3
"""What the agent's file viewer shows for one path: one JSON object on stdout.

Runs as the agent -- the driver starts it through the same sudo line as the
agent's shell -- so it reads exactly what the agent's bash can read.

    kind  text    {"text", "truncated"}
          image   {"data": base64 of the file}
          pdf     {"pages": [base64 PNG, ...], "page_count", "dpi"}
          binary  nothing to show; use the shell
          error   {"error"}
"""
import base64
import json
import os
import stat
import subprocess
import sys
import tempfile

TEXT_LIMIT = 20000                 # characters of a text file shown
IMAGE_LIMIT = 8 * 1024 * 1024      # bytes of an image file shown
PDF_PAGES = 5                      # pages of a PDF rendered
PDF_DPI = 100
TEXTUAL = {"application/json", "application/xml", "application/javascript",
           "application/x-sh", "application/x-shellscript", "application/csv",
           "application/x-yaml", "application/toml", "inode/x-empty",
           "image/svg+xml"}


def view(path: str) -> dict:
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        path = os.path.join(os.environ.get("HOME", "/"), path)
    out = {"path": path}
    try:
        st = os.stat(path)
    except OSError as exc:
        return {**out, "kind": "error", "error": f"{exc.strerror}: {path}"}
    if stat.S_ISDIR(st.st_mode):
        return {**out, "kind": "error", "error": f"Is a directory: {path}"}
    try:
        with open(path, "rb") as fh:
            head = fh.read(8192)
    except OSError as exc:
        return {**out, "kind": "error", "error": f"{exc.strerror}: {path}"}
    mime = subprocess.run(["file", "--brief", "--mime-type", path],
                          capture_output=True, text=True).stdout.strip()
    out.update(mime=mime, bytes=st.st_size)

    if mime == "application/pdf":
        with tempfile.TemporaryDirectory() as tmp:
            info = subprocess.run(["pdfinfo", path], capture_output=True, text=True).stdout
            count = next((int(line.split()[-1]) for line in info.splitlines()
                          if line.startswith("Pages:")), None)
            done = subprocess.run(["pdftoppm", "-r", str(PDF_DPI), "-f", "1", "-l", str(PDF_PAGES),
                                   "-png", path, os.path.join(tmp, "p")],
                                  capture_output=True, text=True)
            if done.returncode != 0:
                return {**out, "kind": "error", "error": done.stderr.strip() or "pdftoppm failed"}
            pages = [base64.b64encode(open(os.path.join(tmp, name), "rb").read()).decode()
                     for name in sorted(os.listdir(tmp))]
        return {**out, "kind": "pdf", "pages": pages, "page_count": count, "dpi": PDF_DPI}

    if mime.startswith("image/") and mime not in TEXTUAL:
        if st.st_size > IMAGE_LIMIT:
            return {**out, "kind": "error", "error": f"image larger than {IMAGE_LIMIT} bytes"}
        with open(path, "rb") as fh:
            return {**out, "kind": "image", "data": base64.b64encode(fh.read()).decode()}

    if mime.startswith("text/") or mime in TEXTUAL or b"\0" not in head:
        with open(path, "rb") as fh:
            raw = fh.read(TEXT_LIMIT * 4 + 4)
        text = raw.decode("utf-8", "replace")
        truncated = len(text) > TEXT_LIMIT or st.st_size > len(raw)
        return {**out, "kind": "text", "text": text[:TEXT_LIMIT], "truncated": truncated}

    return {**out, "kind": "binary"}


if __name__ == "__main__":
    json.dump(view(sys.argv[1] if len(sys.argv) > 1 else ""), sys.stdout)
