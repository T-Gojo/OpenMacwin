"""Platform-neutral clipboard model."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from ..protocol import KIND_FILES, KIND_IMAGE, KIND_TEXT


@dataclass
class ClipItem:
    """One clipboard snapshot, in a form both platforms agree on."""

    kind: str
    text: str = ""
    image_png: bytes = b""
    files: list[Path] = field(default_factory=list)

    @classmethod
    def of_text(cls, text: str) -> "ClipItem":
        return cls(kind=KIND_TEXT, text=text)

    @classmethod
    def of_image(cls, png: bytes) -> "ClipItem":
        return cls(kind=KIND_IMAGE, image_png=png)

    @classmethod
    def of_files(cls, files: list[Path]) -> "ClipItem":
        return cls(kind=KIND_FILES, files=list(files))

    def fingerprint(self) -> str:
        """Stable content hash. Used for echo suppression and de-duplication.

        For files we hash name+size+mtime rather than contents: hashing gigabytes
        on every clipboard poll would be far worse than an occasional resend.
        """
        h = hashlib.sha256()
        h.update(self.kind.encode())
        if self.kind == KIND_TEXT:
            h.update(self.text.encode("utf-8", "replace"))
        elif self.kind == KIND_IMAGE:
            h.update(self.image_png)
        else:
            for p in sorted(self.files, key=str):
                h.update(str(p.name).encode("utf-8", "replace"))
                try:
                    st = p.stat()
                    h.update(f"{st.st_size}:{int(st.st_mtime)}".encode())
                except OSError:
                    pass
        return h.hexdigest()

    def describe(self) -> str:
        if self.kind == KIND_TEXT:
            preview = self.text.replace("\n", " ").replace("\r", " ")
            if len(preview) > 47:
                preview = preview[:47] + "..."
            return f'text ({len(self.text)} chars) "{preview}"'
        if self.kind == KIND_IMAGE:
            return f"image ({len(self.image_png)} bytes PNG)"
        names = ", ".join(p.name for p in self.files[:3])
        more = "" if len(self.files) <= 3 else f" +{len(self.files) - 3} more"
        return f"{len(self.files)} file(s): {names}{more}"

    def is_empty(self) -> bool:
        if self.kind == KIND_TEXT:
            return self.text == ""
        if self.kind == KIND_IMAGE:
            return not self.image_png
        return not self.files


class ClipboardBackend:
    """Interface each platform implements."""

    name = "base"

    def change_counter(self) -> int:
        """Monotonic counter the OS bumps on every clipboard write.

        Lets us poll frequently without actually reading clipboard contents.
        """
        raise NotImplementedError

    def read(self) -> ClipItem | None:
        raise NotImplementedError

    def write(self, item: ClipItem) -> None:
        raise NotImplementedError
