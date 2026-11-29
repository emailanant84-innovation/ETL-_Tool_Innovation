"""Run queued verification, validation, and pipeline requests."""

import argparse
import time
from functools import partial

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from etl_workbench import execution_queue, models, pipeline, scheduler, script_execution
from etl_workbench.database import build_engine, database_url
from etl_workbench.git_source import configured_git_source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Process at most one ready request.")
    parser.add_argument(
        "--profile",
        choices=("development", "production"),
        default="development",
        help="Choose the execution queue this worker processes.",
    )
    args = parser.parse_args()
    engine = build_engine(database_url())
    git = configured_git_source()
    production_only = args.profile == "production"
    queues = [
        partial(execution_queue.process_next, git=git, production_only=production_only),
        partial(scheduler.dispatch_next, git=git, production_only=production_only),
    ]
    if not production_only:
        queues.append(partial(script_execution.process_next, git=git))
    next_queue = 0
    try:
        while True:
            try:
                with Session(engine) as db:
                    for offset in range(len(queues)):
                        index = (next_queue + offset) % len(queues)
                        result = queues[index](db)
                        if result is not None:
                            next_queue = (index + 1) % len(queues)
                            break
                    failed = False
                    if isinstance(result, (models.ExecutionRequest, models.ScriptExecution)):
                        print(
                            f"Request {result.id} {result.state.value}: {result.detail}",
                            flush=True,
                        )
                        failed = result.state != models.ExecutionState.SUCCEEDED or (
                            isinstance(result, models.ScriptExecution)
                            and result.outcome == models.RunOutcome.FAILED
                        )
                    elif isinstance(result, int):
                        run = db.get(models.PipelineRun, result)
                        print(f"Run #{result} {pipeline.run_status(run)}: {run.detail}", flush=True)
                        failed = run.status != models.PipelineStatus.SUCCEEDED
            except OperationalError:
                if args.once:
                    raise
                print("The execution worker could not reach the database. Retrying.", flush=True)
                time.sleep(5)
                continue
            if args.once:
                return int(failed)
            if result is None:
                time.sleep(5)
    except KeyboardInterrupt:
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
