"""Deterministic PDF builders and LibreOffice headless export command helpers."""
from __future__ import annotations

import shlex


def pdf_bytes(text: str) -> bytes:
    """Build a deterministic one-page PDF whose text is readable by pdftotext."""
    escaped = [
        line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in text.splitlines()
    ]
    content = ("BT\n/F1 10 Tf\n54 738 Td\n14 TL\n"
               + "\nT*\n".join(f"({line}) Tj" for line in escaped)
               + "\nET\n").encode("ascii")
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"),
        4: b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"endstream",
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number in range(1, 6):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode("ascii"))
        result.extend(objects[number])
        result.extend(b"\nendobj\n")
    xref = len(result)
    result.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    result.extend(
        b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n"
        + str(xref).encode("ascii") + b"\n%%EOF\n"
    )
    return bytes(result)


def _pdf_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def titled_pdf_bytes(title: str, lines: list[str]) -> bytes:
    """Build a deterministic one-page PDF with a heading and body lines."""
    operations = ["BT", "/F1 22 Tf", "72 730 Td", f"({_pdf_escape(title)}) Tj",
                  "/F1 13 Tf"]
    for line in lines:
        operations.extend(["0 -32 Td", f"({_pdf_escape(line)}) Tj"])
    operations.append("ET")
    stream = ("\n".join(operations) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
         b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"),
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
        + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    payload = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(payload))
        payload.extend(f"{index} 0 obj\n".encode("ascii"))
        payload.extend(obj)
        payload.extend(b"\nendobj\n")
    xref = len(payload)
    payload.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    payload.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    payload.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(payload)


_SAVED_PDF = r'''import pathlib,subprocess,sys,tempfile
source=pathlib.Path(sys.argv[1]);output=pathlib.Path(sys.argv[2]);output.parent.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory(prefix='k22-saved-resume-') as folder:
 profile=pathlib.Path(folder)/'profile'
 done=subprocess.run(['soffice','-env:UserInstallation='+profile.as_uri(),'--headless','--convert-to','pdf','--outdir',str(output.parent),str(source)],capture_output=True,text=True,timeout=120)
 if done.returncode:raise RuntimeError(done.stderr or done.stdout or 'Writer PDF export failed')
 produced=output.parent/(source.stem+'.pdf')
 if produced!=output:
  if output.exists():output.unlink()
  produced.replace(output)
if not output.is_file() or not output.read_bytes().startswith(b'%PDF'):raise RuntimeError('requested PDF was not created')'''


def saved_pdf_command(source: str, output: str) -> str:
    return shlex.join(["python3", "-c", _SAVED_PDF, source, output])
