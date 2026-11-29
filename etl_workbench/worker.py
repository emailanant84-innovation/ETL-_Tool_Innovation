"""Run queued verification, manual batch, and scheduled pipeline requests."""

import argparse
import time

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from etl_workbench import execution_queue, models, scheduler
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
    prefer_schedule = False
    production_only = args.profile == "production"
    try:
        while True:
            try:
                with Session(engine) as db:
                    run_id = (
                        scheduler.dispatch_next(db, git, production_only=production_only)
                        if prefer_schedule
                        else None
                    )
                    request = (
                        execution_queue.process_next(db, git, production_only=production_only)
                        if run_id is None
                        else None
                    )
                    if request is None and run_id is None and not prefer_schedule:
                        run_id = scheduler.dispatch_next(db, git, production_only=production_only)
                    if request is not None:
                        print(
                            f"Request {request.id} {request.state.value}: {request.detail}",
                            flush=True,
                        )
                        prefer_schedule = True
                        failed = request.state != models.ExecutionState.SUCCEEDED
                    elif run_id is not None:
                        run = db.get(models.PipelineRun, run_id)
                        print(f"Run #{run_id} {run.status.value}: {run.detail}", flush=True)
                        prefer_schedule = False
                        failed = run.status != models.PipelineStatus.SUCCEEDED
                    else:
                        failed = False
            except OperationalError:
                if args.once:
                    raise
                print("The execution worker could not reach the database. Retrying.", flush=True)
                time.sleep(5)
                continue
            if args.once:
                return int(failed)
            if request is None and run_id is None:
                time.sleep(5)
    except KeyboardInterrupt:
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
