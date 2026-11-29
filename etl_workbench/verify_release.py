"""Operator CLI for repeatable file-based checks of approved PySpark releases."""

import argparse
import json
import os
import selectors
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from etl_workbench import models as m
from etl_workbench.database import build_engine, database_url
from etl_workbench.git_source import GitSource, GitUnavailable, configured_git_source, sha256
from etl_workbench.mapping_engine import prepare_input
from etl_workbench.quality_engine import blocking_failures, evaluate_quality
from etl_workbench.release_contract import (
    HARNESS,
    MAX_ROWS,
    RESULT_PREFIX,
    RowFingerprint,
    canonical_json,
    fingerprint_fixture,
    fingerprint_rows,
)
from etl_workbench.schemas import ManifestFile, ReleaseManifest

MAX_LOG_BYTES = 4 * 1024 * 1024
TIMEOUT_SECONDS = 120
STOP_POLL_SECONDS = 0.5


class VerificationError(RuntimeError):
    pass


class ContainerCleanupError(VerificationError):
    pass


def capture_output(command: list[str], check_stop: Callable[[], None] | None = None) -> bytes:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    next_check = time.monotonic()
    output = bytearray()

    def wait_time() -> float:
        nonlocal next_check
        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            raise VerificationError("The execution container timed out.")
        if check_stop is None:
            return remaining
        if now >= next_check:
            check_stop()
            next_check = now + STOP_POLL_SECONDS
        return min(remaining, max(0, next_check - time.monotonic()))

    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        assert process.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if not selector.select(wait_time()):
                        continue
                    chunk = os.read(process.stdout.fileno(), 64 * 1024)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_LOG_BYTES:
                        raise VerificationError(
                            "The execution container exceeded its output limit."
                        )
            while process.poll() is None:
                try:
                    process.wait(timeout=wait_time())
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise VerificationError(
                    f"The execution container exited with status {process.returncode}."
                )
        finally:
            if process.poll() is None:
                process.kill()
    return bytes(output)


SPARK_ENTRYPOINT = "/opt/spark/bin/spark-submit"
SPARK_ARGS = [
    "--master",
    "local[2]",
    "--driver-memory",
    "768m",
    "--conf",
    "spark.driver.maxResultSize=32m",
    "--conf",
    "spark.ui.enabled=false",
    "--conf",
    "spark.driver.host=127.0.0.1",
    "--conf",
    "spark.driver.bindAddress=127.0.0.1",
]


def run_container(
    directory: Path,
    image_id: str,
    entrypoint: str,
    args: list[str],
    check_stop: Callable[[], None] | None = None,
) -> bytes:
    name = f"etl-job-{uuid4().hex}"
    options = [
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--user=185:185",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--cpus=2",
        "--memory=2g",
        "--pids-limit=256",
        "--log-driver=none",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=1g",
        "--workdir=/tmp",
        "--env=HOME=/tmp",
        "--env=SPARK_LOCAL_IP=127.0.0.1",
        "--env=PYTHONDONTWRITEBYTECODE=1",
        "--mount",
        f"type=bind,source={directory},target=/workbench,readonly",
        f"--entrypoint={entrypoint}",
        image_id,
        *args,
    ]
    created = False
    try:
        if check_stop is None:
            return capture_output(["docker", "run", "--rm", *options])

        # Create before attaching so cancellation always has a known container to remove.
        check_stop()
        result = subprocess.run(
            ["docker", "create", *options], capture_output=True, timeout=10, check=False
        )
        if result.returncode:
            raise VerificationError("Docker could not create the execution container.")
        created = True
        check_stop()
        return capture_output(["docker", "start", "-a", name], check_stop)
    except OSError as exc:
        raise VerificationError("Docker is unavailable on the verifier host.") from exc
    except subprocess.TimeoutExpired as exc:
        raise VerificationError("The execution container timed out.") from exc
    finally:
        removed = False
        with suppress(OSError, subprocess.TimeoutExpired):
            result = subprocess.run(
                ["docker", "rm", "-f", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            removed = result.returncode == 0
        if created and not removed:
            raise ContainerCleanupError(
                "Docker could not confirm removal of the execution container."
            )


def container_rows(
    directory: Path, image_id: str, check_stop: Callable[[], None] | None = None
) -> list[dict]:
    output = run_container(
        directory,
        image_id,
        SPARK_ENTRYPOINT,
        [
            *SPARK_ARGS,
            "/workbench/harness.py",
            "/workbench/approved_job.py",
            "/workbench/source.csv",
            str(MAX_ROWS),
        ],
        check_stop,
    )
    results = [
        line.removeprefix(RESULT_PREFIX)
        for line in output.splitlines()
        if line.startswith(RESULT_PREFIX)
    ]
    if len(results) != 1:
        raise VerificationError("The PySpark job did not return exactly one verification result.")
    try:
        rows = json.loads(results[0])
        fingerprint_rows(rows)
        return rows
    except (UnicodeError, ValueError) as exc:
        raise VerificationError("The PySpark job returned invalid or oversized JSON rows.") from exc


def container_result(directory: Path, image_id: str) -> RowFingerprint:
    return fingerprint_rows(container_rows(directory, image_id))


def verified_blob(git: GitSource, commit: str, file: ManifestFile) -> bytes:
    data = git.read_blob(commit, file.path)
    if sha256(data) != file.sha256:
        raise VerificationError("A Git file does not match the approved manifest.")
    return data


def checked_manifest(release: m.Release) -> ReleaseManifest:
    if sha256(canonical_json(release.manifest)) != release.manifest_sha256:
        raise VerificationError("The stored release manifest fingerprint has changed.")
    manifest = ReleaseManifest.model_validate(release.manifest)
    if manifest.feature_id != release.feature_id or manifest.version != release.version:
        raise VerificationError("The release identity does not match its manifest.")
    return manifest


def approved_manifest(release: m.Release) -> ReleaseManifest:
    authorization = release.authorization
    if (
        release.approved_at is None
        or authorization is None
        or authorization.approved_by is None
        or authorization.approved_by == authorization.submitted_by
        or authorization.approved_manifest_sha256 != release.manifest_sha256
    ):
        raise VerificationError(
            "Approve the release with an independent reviewer before execution."
        )
    return checked_manifest(release)


@contextmanager
def prepared_files(files: dict[str, bytes]) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="etl-verification-", dir="/tmp") as work_dir:
        directory = Path(work_dir)
        directory.chmod(0o755)
        for filename, data in files.items():
            path = directory / filename
            path.write_bytes(data)
            path.chmod(0o644)
        yield directory


def prepared_job(git: GitSource, manifest: ReleaseManifest, source: bytes):
    job = verified_blob(git, manifest.commit_sha, manifest.job)
    harness = HARNESS.read_bytes()
    if sha256(harness) != manifest.harness_sha256:
        raise VerificationError("Use the verifier version recorded by the release.")
    return prepared_files({"harness.py": harness, "approved_job.py": job, "source.csv": source})


def verify(
    db: Session,
    release: m.Release,
    git: GitSource,
    *,
    on_result: Callable[[m.ReleaseCheck], None] | None = None,
) -> m.ReleaseCheck:
    manifest = approved_manifest(release)
    release_id = release.id
    # Release the database connection before waiting on the runtime.
    db.commit()
    actual = None
    try:
        source = verified_blob(git, manifest.commit_sha, manifest.input_file)
        expected_file = verified_blob(git, manifest.commit_sha, manifest.expected_file)
        expected = fingerprint_fixture(expected_file)
        if expected != RowFingerprint(manifest.expected_rows, manifest.expected_rows_sha256):
            raise VerificationError("The expected fixture does not match its recorded output.")
        source = prepare_input(source, manifest.mapping)
        blocks = 0
        with prepared_job(git, manifest, source) as directory:
            if manifest.quality_policy is None:
                actual = container_result(directory, manifest.image_id)
            else:
                rows = container_rows(directory, manifest.image_id)
                actual = fingerprint_rows(rows)
                blocks = blocking_failures(evaluate_quality(rows, manifest.quality_policy))

        if blocks:
            outcome, detail = (
                m.VerificationOutcome.FAILED,
                "Fixture output failed blocking quality rules.",
            )
        elif actual == expected:
            outcome, detail = m.VerificationOutcome.PASSED, "Output matched the approved fixture."
        else:
            outcome, detail = (
                m.VerificationOutcome.FAILED,
                "Output differs from the approved fixture.",
            )
    except (GitUnavailable, ValueError, VerificationError, OSError) as exc:
        outcome = m.VerificationOutcome.ERROR
        detail = (
            "Could not prepare the verification files." if isinstance(exc, OSError) else str(exc)
        )

    check = m.ReleaseCheck(
        release_id=release_id,
        outcome=outcome,
        detail=detail[:200],
        actual_rows=actual.count if actual else None,
        actual_sha256=actual.sha256 if actual else None,
    )
    db.add(check)
    if on_result is not None:
        db.flush()
        on_result(check)
    db.commit()
    return check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_id", type=UUID)
    args = parser.parse_args()
    engine = build_engine(database_url())
    try:
        with Session(engine) as db:
            release = db.get(m.Release, args.release_id)
            if release is None:
                parser.exit(2, "Release not found.\n")
            try:
                check = verify(db, release, configured_git_source())
            except VerificationError as exc:
                parser.exit(2, f"{exc}\n")
            print(f"{check.outcome.value}: {check.detail}")
            return 0 if check.outcome == m.VerificationOutcome.PASSED else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
