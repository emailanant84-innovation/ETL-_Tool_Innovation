import hashlib
import os
import re
import subprocess
from pathlib import Path, PurePosixPath

COMMIT_PATTERN = r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
MAX_BLOB_BYTES = 1_048_576


class GitUnavailable(RuntimeError):
    pass


class GitSource:
    def __init__(self, root: Path):
        self.root = root

    def _git(self, *args: str) -> bytes:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.root), "--no-replace-objects", "--literal-pathspecs", *args],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitUnavailable("The configured Git repository is unavailable.") from exc
        if result.returncode:
            raise ValueError(
                "The requested Git object is unavailable in the configured repository."
            )
        return result.stdout

    def read_blob(self, commit: str, path: str) -> bytes:
        if not re.fullmatch(COMMIT_PATTERN, commit):
            raise ValueError("Enter a full Git commit SHA.")
        file_path = PurePosixPath(path)
        if (
            file_path.is_absolute()
            or ".." in file_path.parts
            or len(file_path.parts) == 0
            or file_path.as_posix() != path
            or not path.isprintable()
        ):
            raise ValueError("Enter a file path relative to the Git repository root.")

        # Reject tag, tree, symlink and submodule objects.
        if self._git("cat-file", "-t", commit).strip() != b"commit":
            raise ValueError("The supplied SHA must identify a commit.")
        entry = self._git("ls-tree", "--full-tree", "-z", commit, "--", path)
        metadata, _, file_name = entry.removesuffix(b"\0").partition(b"\t")
        fields = metadata.split()
        if (
            len(fields) != 3
            or file_name != path.encode()
            or fields[0] not in (b"100644", b"100755")
        ):
            raise ValueError("The path must identify a regular file at the supplied commit.")
        object_id = fields[2].decode("ascii")
        if int(self._git("cat-file", "-s", object_id)) > MAX_BLOB_BYTES:
            raise ValueError("Git files used for verification must be 1 MiB or smaller.")
        return self._git("cat-file", "blob", object_id)


def configured_git_source() -> GitSource:
    root = os.environ.get("ETL_GIT_REPOSITORY", str(Path(__file__).resolve().parents[1]))
    return GitSource(Path(root).resolve())


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def excerpt(blob: bytes, start_line: int, end_line: int) -> str:
    if b"\0" in blob:
        raise ValueError("Code links require a UTF-8 text file.")
    try:
        lines = blob.decode("utf-8").removesuffix("\n").split("\n") if blob else []
    except UnicodeDecodeError as exc:
        raise ValueError("Code links require a UTF-8 text file.") from exc
    if end_line < start_line or end_line > len(lines) or end_line - start_line >= 500:
        raise ValueError("Choose an existing range of up to 500 lines.")
    return "\n".join(line.removesuffix("\r") for line in lines[start_line - 1 : end_line])
