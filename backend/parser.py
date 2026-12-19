from pathlib import Path
import pymupdf

def extract_text_path(file_path: str):
    path = Path(file_path)
    if path.suffix.lower() == ".pdf":
        with pymupdf.open(path) as doc:
            return "\n".join(page.get_text("text") for page in doc).strip()
    return path.read_text(encoding = "utf-8", errors = "ignore").strip()


def extract_text_from_bytes(filename: str, data : bytes) -> str:
    if filename.lower().endswith(".pdf"):
        with pymupdf.open(stream = data, filetype = "pdf") as doc:
            return "\n".join(page.get_text("text") for page in doc).strip()
    return data.decode("utf-8", errors = "ignore").strip()