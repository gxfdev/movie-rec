"""WebHDFS 客户端：建目录、上传、探测。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

from common.config import webhdfs_base


class WebHDFSError(RuntimeError):
    pass


class WebHDFS:
    def __init__(self, base: str | None = None, timeout: int = 30) -> None:
        self.base = (base or webhdfs_base()).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def _path(path: str) -> str:
        return "/" + path.lstrip("/")

    def ensure_dir(self, path: str) -> None:
        response = self.session.put(
            f"{self.base}{self._path(path)}",
            params={"op": "MKDIRS"},
            timeout=self.timeout,
        )
        if response.status_code not in (200, 201):
            raise WebHDFSError(
                f"WebHDFS MKDIRS failed {response.status_code}: {response.text[:200]}"
            )

    def exists(self, path: str) -> bool:
        response = self.session.get(
            f"{self.base}{self._path(path)}",
            params={"op": "GETFILESTATUS"},
            timeout=self.timeout,
        )
        return response.status_code == 200

    def upload(self, local_path: str | os.PathLike[str], hdfs_path: str) -> None:
        """两步 PUT：先申请重定向，再向 DataNode 写数据。

        requests 在自动重定向时会丢弃 PUT body，因此必须手动处理 307。
        """
        params = {"op": "CREATE", "overwrite": "true"}
        response = self.session.put(
            f"{self.base}{self._path(hdfs_path)}",
            params=params,
            allow_redirects=False,
            timeout=self.timeout,
        )
        if response.status_code == 201:
            return
        if response.status_code != 307:
            raise WebHDFSError(
                f"WebHDFS CREATE failed {response.status_code}: {response.text[:200]}"
            )
        location = response.headers.get("Location")
        if not location:
            raise WebHDFSError("WebHDFS CREATE returned 307 without Location")
        with open(local_path, "rb") as fh:
            write = requests.put(location, data=fh, timeout=max(self.timeout, 120))
        if write.status_code != 201:
            raise WebHDFSError(
                f"WebHDFS write failed {write.status_code}: {write.text[:200]}"
            )

    def upload_bytes(self, payload: bytes, hdfs_path: str) -> None:
        params = {"op": "CREATE", "overwrite": "true"}
        response = self.session.put(
            f"{self.base}{self._path(hdfs_path)}",
            params=params,
            allow_redirects=False,
            timeout=self.timeout,
        )
        if response.status_code == 201:
            return
        if response.status_code != 307:
            raise WebHDFSError(
                f"WebHDFS CREATE failed {response.status_code}: {response.text[:200]}"
            )
        location = response.headers.get("Location")
        if not location:
            raise WebHDFSError("WebHDFS CREATE returned 307 without Location")
        write = requests.put(location, data=payload, timeout=max(self.timeout, 120))
        if write.status_code != 201:
            raise WebHDFSError(
                f"WebHDFS write failed {write.status_code}: {write.text[:200]}"
            )

    def listdir(self, path: str) -> list[dict[str, Any]]:
        response = self.session.get(
            f"{self.base}{self._path(path)}",
            params={"op": "LISTSTATUS"},
            timeout=self.timeout,
        )
        if response.status_code != 200:
            raise WebHDFSError(
                f"WebHDFS LISTSTATUS failed {response.status_code}: {response.text[:200]}"
            )
        payload = response.json()
        return payload.get("FileStatuses", {}).get("FileStatus", [])

    def upload_dir(self, local_dir: str | os.PathLike[str], hdfs_dir: str) -> list[str]:
        uploaded: list[str] = []
        root = Path(local_dir)
        if not root.exists():
            return uploaded
        self.ensure_dir(hdfs_dir)
        for path in sorted(root.iterdir()):
            if path.is_file():
                target = f"{hdfs_dir.rstrip('/')}/{path.name}"
                self.upload(path, target)
                uploaded.append(target)
        return uploaded
