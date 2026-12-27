"""Talk to a Keeps library with a key that can only add to this computer's backup."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

CODE = re.compile(r"keeps/([A-Za-z0-9.-]+(?::\d{1,5})?)/([0-9a-f-]{36})\.([\w-]{43})")
CHUNK = 1024 * 1024


class KeepsError(RuntimeError):
    """Keeps refused this request. Sending it again unchanged will not help."""


class Unreachable(KeepsError):
    """No connection, or a temporary fault. Try again later."""


class Disconnected(KeepsError):
    """The key no longer works."""


class Full(KeepsError):
    """The library has no space left."""


class ContentChanged(KeepsError):
    """The bytes sent did not match the fingerprint, so storage refused them."""


@dataclass(frozen=True)
class Connection:
    host: str
    device: str
    secret: str

    @property
    def base(self) -> str:
        local = self.host.split(":")[0] in {"localhost", "127.0.0.1"}
        return f"{'http' if local else 'https'}://{self.host}"

    @classmethod
    def from_code(cls, code: str) -> Connection:
        match = CODE.fullmatch(code.strip())
        if not match:
            raise ValueError("That is not a Keeps connection code. Copy it again from Keeps → Backups.")
        return cls(*match.groups())


class Keeps:
    def __init__(self, connection: Connection):
        import httpx2

        self.http = httpx2
        self.connection = connection
        self.client = httpx2.Client(timeout=httpx2.Timeout(60, connect=10), trust_env=False)

    def close(self) -> None:
        self.client.close()

    def call(self, action: str, **body) -> dict:
        key = f"{self.connection.device}.{self.connection.secret}"
        try:
            response = self.client.post(f"{self.connection.base}/api/backup", json={"action": action, **body},
                                        headers={"Authorization": f"Bearer {key}"})
            data = response.json()
        except (self.http.HTTPError, ValueError) as error:
            raise Unreachable("Shelf can’t reach Keeps.") from error
        if response.status_code == 200:
            return data
        message = str(data.get("error", "Keeps refused the request.")) if isinstance(data, dict) else ""
        kind = {401: Disconnected, 507: Full, 400: KeepsError}.get(response.status_code, Unreachable)
        raise kind(message)

    def upload(self, target: dict, path: Path, size: int) -> None:
        """Send one file straight to storage, which checks its length and SHA-256 before accepting it."""
        def content() -> Iterator[bytes]:
            left = size
            with path.open("rb") as stream:
                while left and (block := stream.read(min(CHUNK, left))):
                    left -= len(block)
                    yield block
            if left:
                raise ContentChanged("The file changed while it was being uploaded.")
        try:
            response = self.client.put(target["url"], content=content(),
                                       headers={**target["headers"], "Content-Length": str(size)})
        except self.http.HTTPError as error:
            raise Unreachable("The upload was interrupted.") from error
        if response.status_code == 400:
            raise ContentChanged("The file changed while it was being uploaded.")
        if response.status_code != 200:
            raise Unreachable(f"Storage did not accept the upload (HTTP {response.status_code}).")
