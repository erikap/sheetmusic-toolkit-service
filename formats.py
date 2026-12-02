"""Media types and format checks for the file resources the service handles."""

from pathlib import Path

PDF_FORMAT = "application/pdf"
MUSICXML_FORMAT = "application/vnd.recordare.musicxml+xml"

MUSICXML_FORMATS = {
    MUSICXML_FORMAT,
    "application/vnd.recordare.musicxml",
    "application/xml",
    "text/xml",
}


def is_pdf(file):
    format_uri = file.get("format", {}).get("value", PDF_FORMAT)
    name = file.get("name", {}).get("value", "upload.pdf")
    return format_uri == PDF_FORMAT or Path(name).suffix.lower() == ".pdf"


def is_musicxml(file):
    format_uri = (file.get("format", {}).get("value") or "").split(";")[0].strip()
    name = file.get("name", {}).get("value", "")
    return format_uri in MUSICXML_FORMATS or Path(name).suffix.lower() in (
        ".musicxml",
        ".mxl",
        ".xml",
    )
