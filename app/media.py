import os
import uuid
from pathlib import Path

from mutagen.mp4 import MP4

ALLOWED_EXT = {".mp4", ".mov"}
CHUNK = 1024 * 1024


class UploadError(ValueError):
    """Помилка в завантаженому файлі: текст показується користувачу."""


class MediaStore:
    def __init__(self, base_dir: str):
        self.dir = Path(base_dir) / "uploads"
        self.dir.mkdir(parents=True, exist_ok=True)

    def save_upload(self, filename: str, fileobj, max_bytes: int) -> tuple[str, int]:
        ext = os.path.splitext(filename or "")[1].lower()
        if ext not in ALLOWED_EXT:
            raise UploadError("Unsupported file type. Upload an MP4 or MOV video.")
        path = self.dir / f"{uuid.uuid4().hex}{ext}"
        size = 0
        try:
            with open(path, "wb") as out:
                while True:
                    chunk = fileobj.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise UploadError(f"File is too large. The limit is {max_bytes // (1024 * 1024)} MB.")
                    out.write(chunk)
            if size == 0:
                raise UploadError("The uploaded file is empty.")
            with open(path, "rb") as f:
                head = f.read(12)
            if head[4:8] != b"ftyp":
                raise UploadError("This file does not look like a valid MP4/MOV video.")
        except Exception:
            self.delete(str(path))
            raise
        return str(path), size

    @staticmethod
    def duration_seconds(path: str) -> float:
        try:
            length = MP4(path).info.length
        except Exception:
            raise UploadError("Could not read the video. Please upload an MP4 (H.264) or MOV file.")
        if not length or length <= 0:
            raise UploadError("Could not determine the video duration.")
        return float(length)

    def delete(self, path: str) -> bool:
        if not path:
            return False
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return False

    def is_inside(self, path: str) -> bool:
        try:
            return Path(path).resolve().is_relative_to(self.dir.resolve())
        except OSError:
            return False

    def list_files(self) -> list[Path]:
        return [p for p in self.dir.iterdir() if p.is_file()]
