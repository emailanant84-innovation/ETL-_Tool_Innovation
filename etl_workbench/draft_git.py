"""Write feature draft commits without changing the repository checkout or main index."""

import os
import tempfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from uuid import UUID

from etl_workbench.git_source import (
    MAX_BLOB_BYTES,
    GitSource,
    GitUnavailable,
    configured_git_source,
)

TEMPLATE = """def transform(spark, source_path):
    return spark.read.option("header", True).csv(source_path)
"""
DIFF_LIMIT = 128_000


class DraftConflict(ValueError):
    pass


def draft_branch(draft_id: UUID) -> str:
    return f"workbench/drafts/{draft_id}"


def python_bytes(path: str, source: str) -> bytes:
    try:
        content = source.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Save the Python file as UTF-8 text.") from exc
    if len(content) > MAX_BLOB_BYTES:
        raise ValueError("The Python file must be 1 MiB or smaller.")
    if "\0" in source:
        raise ValueError("Python files cannot contain null characters.")
    try:
        compile(content, path, "exec")
    except SyntaxError as exc:
        raise ValueError(f"Python syntax error on line {exc.lineno or 1}. {exc.msg}") from exc
    return content


class DraftGit(GitSource):
    def default_commit(self) -> str:
        try:
            return self._git("rev-parse", "--verify", "HEAD^{commit}").strip().decode("ascii")
        except ValueError as exc:
            raise GitUnavailable("The configured Git repository has no default commit.") from exc

    def branch_tip(self, draft_id: UUID) -> str | None:
        ref = "refs/heads/" + draft_branch(draft_id)
        for entry in self._git(
            "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)", ref
        ).splitlines():
            name, commit, target = entry.decode("utf-8").split("\0", 2)
            if name == ref:
                if target:
                    raise GitUnavailable("A draft branch must refer directly to its commit.")
                return commit
        return None

    def read_python(self, commit: str, path: str) -> str | None:
        if self.entry(commit, path) is None:
            return None
        content = self.read_blob(commit, path)
        try:
            if b"\0" in content:
                raise ValueError("The committed Python file must contain UTF-8 text.")
            return content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("The committed Python file must contain UTF-8 text.") from exc

    def validate_target(self, base: str, path: str, new_file: bool) -> None:
        parts = PurePosixPath(path).parts
        if (
            not path.endswith(".py")
            or "\\" in path
            or any(part.casefold() == ".git" for part in parts)
        ):
            raise ValueError("Choose a repository-relative path ending in .py.")
        self.require_commit(base)
        source = self.read_python(base, path)
        if new_file and source is not None:
            raise ValueError("That file already exists at the base commit.")
        if not new_file and source is None:
            raise ValueError("The file is missing at the base commit. Select New Python file.")
        if new_file:
            for parent in PurePosixPath(path).parents:
                if parent == PurePosixPath("."):
                    break
                entry = self.entry(base, parent.as_posix())
                if entry:
                    if entry[0] != b"040000":
                        raise ValueError("A parent of this path is not a Git directory.")
                    break

    def history(self, base: str, head: str) -> list[tuple[str, str, str, str]]:
        if base == head:
            return []
        output = self._git(
            "log",
            "--first-parent",
            "--encoding=UTF-8",
            "--max-count=50",
            "--format=%H%x00%an%x00%aI%x00%s",
            head,
            "^" + base,
            "--",
        )
        return [tuple(line.split("\0", 3)) for line in output.decode("utf-8").split("\n") if line]

    def diff(self, start: str, end: str, path: str) -> tuple[str, bool]:
        content = self._git(
            "--no-pager",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-color",
            "--text",
            start,
            end,
            "--",
            path,
        ).decode("utf-8")
        return content[:DIFF_LIMIT], len(content) > DIFF_LIMIT

    def commit(
        self,
        draft_id: UUID,
        base: str,
        expected: str,
        path: str,
        source: str,
        message: str,
        username: str,
    ) -> str:
        tip = self.branch_tip(draft_id)
        parent = tip or base
        if expected != parent:
            raise DraftConflict("The draft changed. Reload its latest commit before saving.")
        content = python_bytes(path, source)
        if self.read_python(parent, path) == source:
            raise ValueError("Edit the file before creating a commit.")
        entry = self.entry(parent, path)
        mode = entry[0].decode("ascii") if entry is not None else "100644"
        email = f"{username}@operators.workbench.invalid"
        now = datetime.now(UTC).isoformat()
        with tempfile.TemporaryDirectory(prefix="etl-draft-", dir="/tmp") as directory:
            env = os.environ | {
                "GIT_INDEX_FILE": directory + "/index",
                "GIT_AUTHOR_NAME": username,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_AUTHOR_DATE": now,
                "GIT_COMMITTER_NAME": username,
                "GIT_COMMITTER_EMAIL": email,
                "GIT_COMMITTER_DATE": now,
            }
            try:
                blob = (
                    self._git("hash-object", "-w", "--stdin", stdin=content, env=env)
                    .strip()
                    .decode("ascii")
                )
                self._git("read-tree", parent, env=env)
                self._git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", env=env)
                tree = self._git("write-tree", env=env).strip().decode("ascii")
                commit = (
                    self._git(
                        "-c",
                        "i18n.commitEncoding=utf-8",
                        "commit-tree",
                        tree,
                        "-p",
                        parent,
                        "--no-gpg-sign",
                        "-F",
                        "-",
                        stdin=(message + "\n").encode("utf-8"),
                        env=env,
                    )
                    .strip()
                    .decode("ascii")
                )
            except ValueError as exc:
                raise GitUnavailable(
                    "The configured repository could not write the draft commit."
                ) from exc

        ref = "refs/heads/" + draft_branch(draft_id)
        try:
            self._git(
                "-c",
                "core.hooksPath=/dev/null",
                "update-ref",
                "--no-deref",
                ref,
                commit,
                tip or "0" * len(base),
            )
        except ValueError as exc:
            if self.branch_tip(draft_id) != tip:
                raise DraftConflict(
                    "The draft changed. Reload its latest commit before saving."
                ) from exc
            raise GitUnavailable(
                "The configured repository could not update the draft branch."
            ) from exc
        return commit


def configured_draft_git() -> DraftGit:
    return DraftGit(configured_git_source().root)
