"""Publish immutable review branches and production tags through standard Git."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import UUID

from etl_workbench.git_source import COMMIT_PATTERN, GitSource, GitUnavailable, sha256


class DeliveryConflict(ValueError):
    pass


def review_branch(release_id: UUID) -> str:
    return f"workbench/review/{release_id}"


def production_tag(release_id: UUID) -> str:
    return f"workbench/production/{release_id}"


@dataclass(frozen=True)
class ReviewSettings:
    remote_name: str | None
    target_branch: str
    web_url: str | None

    def compare_url(self, release_id: UUID, branch: str) -> str | None:
        if not self.web_url:
            return None
        try:
            url = urlsplit(self.web_url)
        except ValueError:
            return None
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.query
            or url.fragment
        ):
            return None
        target = quote(branch, safe="")
        source = quote(review_branch(release_id), safe="")
        return f"{self.web_url.rstrip('/')}/compare/{target}...{source}"


def review_settings() -> ReviewSettings:
    return ReviewSettings(
        os.getenv("ETL_GIT_REVIEW_REMOTE"),
        os.getenv("ETL_GIT_REVIEW_TARGET", "main"),
        os.getenv("ETL_GIT_REVIEW_WEB_URL"),
    )


class ReviewGit:
    def __init__(self, git: GitSource, settings: ReviewSettings):
        self.git = git
        self.branch = settings.target_branch
        if not settings.remote_name:
            raise GitUnavailable("Configure a Git review remote on the application host.")
        try:
            git._git("check-ref-format", "refs/heads/" + self.branch)
            urls = (
                git._git("remote", "get-url", "--push", "--all", "--", settings.remote_name)
                .decode("utf-8")
                .splitlines()
            )
        except ValueError as exc:
            raise GitUnavailable("Configure a valid Git review remote and target branch.") from exc
        if (
            len(urls) != 1
            or not urls[0]
            or len(self.branch) > 255
            or self.branch.startswith("workbench/review/")
        ):
            raise GitUnavailable(
                "Choose one Git destination and a target outside Workbench review branches."
            )
        url = urls[0]
        if ":" not in url:
            url = str((git.root / Path(url).expanduser()).resolve())
        self.url = url
        self.fingerprint = sha256((url + "\0" + self.branch).encode())

    def remote(self, *args: str) -> bytes:
        return self.git._git(*args, env=os.environ | {"GIT_TERMINAL_PROMPT": "0"}, timeout=30)

    def ref(self, ref: str) -> str | None:
        try:
            output = self.remote("ls-remote", "--refs", "--", self.url, ref)
        except ValueError as exc:
            raise GitUnavailable("The Git review remote could not be reached.") from exc
        for line in output.decode("utf-8").splitlines():
            oid, _, name = line.partition("\t")
            if name == ref and re.fullmatch(COMMIT_PATTERN, oid):
                return oid
        return None

    def publish(self, ref: str, oid: str) -> None:
        before = self.ref(ref)
        if before == oid:
            return
        if before is not None:
            raise DeliveryConflict("The destination already contains a different Git object.")
        try:
            self.remote(
                "push",
                "--no-follow-tags",
                "--recurse-submodules=no",
                f"--force-with-lease={ref}:",
                "--",
                self.url,
                f"{oid}:{ref}",
            )
        except (GitUnavailable, ValueError) as exc:
            actual = self.ref(ref)
            if actual == oid:
                return
            if actual is not None:
                raise DeliveryConflict(
                    "The destination already contains a different Git object."
                ) from exc
            raise GitUnavailable(
                "The Git remote rejected the publication. Check its access and retry."
            ) from exc
        if self.ref(ref) != oid:
            raise GitUnavailable(
                "The Git remote did not confirm the published object. Retry the request."
            )

    def reviewed_tip(self, commit: str) -> str:
        ref = "refs/heads/" + self.branch
        observed = self.ref(ref)
        if observed is None:
            raise DeliveryConflict("The review target branch is missing on the remote.")
        try:
            self.git.require_commit(observed)
        except ValueError:
            try:
                self.remote(
                    "fetch",
                    "--no-tags",
                    "--no-recurse-submodules",
                    "--no-write-fetch-head",
                    "--refmap=",
                    "--",
                    self.url,
                    ref,
                )
                self.git.require_commit(observed)
            except ValueError as exc:
                raise GitUnavailable(
                    "The review target could not be fetched. Retry the promotion."
                ) from exc
        try:
            self.git._git("merge-base", "--is-ancestor", commit, observed)
        except ValueError as exc:
            raise DeliveryConflict(
                "Merge the exact release commit into the remote review target first."
            ) from exc
        if self.ref(ref) != observed:
            raise DeliveryConflict(
                "The remote review target changed during the check. Retry the promotion."
            )
        return observed

    def annotated_tag(self, tag: str, commit: str, timestamp: int, metadata: bytes) -> str:
        header = (
            f"object {commit}\ntype commit\ntag {tag}\n"
            f"tagger ETL Workbench <workbench@operators.workbench.invalid> {timestamp} +0000\n\n"
        ).encode()
        try:
            return self.git._git("mktag", stdin=header + metadata + b"\n").strip().decode("ascii")
        except ValueError as exc:
            raise GitUnavailable(
                "The repository could not write the annotated production tag."
            ) from exc
