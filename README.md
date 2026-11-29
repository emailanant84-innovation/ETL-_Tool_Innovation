# ETL Tool Innovation

A self-hosted workbench for designing, validating, and operating ETL pipelines. The workbench supports requirements and validation tracking, Git traceability, independent release approval, repeatable verification of a PySpark release, a development batch pipeline, no-code field mappings, development scheduling, an Iceberg dataset archive, release-scoped data quality checks, checkpointed CSV ingestion, and managed PostgreSQL extraction.

## Current workflow

1. Create a Feature. The application creates a linked Validation Epic with Engagement, Script Plan, Script Review, Script Execution, Script Findings, and Final Review.
2. Add one or more User Stories. Each story can contain technical requirement, design, and other subtasks. Track each work item through statuses from To Do to Done.
3. Record the plan status and brief completion notes in Script Plan.
4. Add Python or PySpark test scripts in Script Execution. Each script must link to one or more technical requirements from the same feature. The requirement view shows its associated scripts.
5. Run approved Git scripts from Script Execution or record outcomes for scripts executed separately. Review the evidence in Run History and track discrepancies under Script Findings.
6. Open Final Review to confirm requirement coverage, resolve remaining findings, and record validation sign-off.

Operators record workflow updates and script execution evidence in the workbench. A dedicated worker runs queued verification, validation, and pipeline jobs from a trusted host using the same application database.

## Run locally

Requires Python 3.12+, [uv](https://docs.astral.sh/uv/), and Node.js 22.12+.

```sh
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked python -m etl_workbench.operators create build-author --role author
uv run --locked python -m etl_workbench.operators create release-reviewer --role approver
npm --prefix web ci
npm --prefix web run build
uv run --locked uvicorn etl_workbench.main:app --port 8765
```

Open the workbench and enter the token printed by the provisioning command. API clients can send the same token in the `Authorization: Bearer` header. For frontend development with hot reload, keep the API running and use `npm --prefix web run dev`. [Workbench](http://127.0.0.1:8765/) · [OpenAPI documentation](http://127.0.0.1:8765/docs)

SQLite is the local default. To use PostgreSQL, set `DATABASE_URL` to a `postgresql+psycopg://` connection string before running migrations and starting the API. Supply the connection string through the environment.

## Manage operator access

All signed-in users can read the workspace. The server checks roles for changes.

| Role | Workspace permissions |
| --- | --- |
| `viewer` | Read features, evidence, and pipeline data |
| `author` | Edit delivery work, create drafts, code links, mappings, lookup versions, quality policies, and release candidates, and publish review branches |
| `validator` | Manage validation and script evidence, triage quality findings, review held deliveries, and queue or cancel fixture checks and validation scripts |
| `operator` | Configure ingestion, land batches, manage schedules, submit and stop runs, and promote and activate reviewed releases |
| `approver` | Approve release manifests and committed validation scripts submitted by a different account |

Repeat `--role` to assign multiple roles to one account. Use `python -m etl_workbench.operators rotate <username>` to issue a replacement token or `disable <username>` to revoke access. Both commands revoke browser sessions. Browser sessions last eight hours. Serve shared deployments over HTTPS so that browser session cookies are marked Secure.

## Edit Python and PySpark drafts

1. Open **Code** in a feature and select **New Draft**. Choose an existing `.py` file or start a new PySpark job from the template. Supply a base commit SHA or leave it blank to use the configured repository's HEAD.
2. Edit the file, enter a commit message, and select **Commit Draft**. The server checks Python syntax and records the signed-in author's name. **Git history** lists the most recent draft commits. Use **Compare with Base** or **View Diff** to review committed changes.
3. Place the cursor on a committed line or select a range in the editor. Choose a technical requirement and use **Link Line** or **Link Lines** to record that exact range and commit. The associated requirement shows the committed excerpt.
4. Select **Create Release Candidate** to open the release form with the committed job path and SHA. Supply the fixture paths and runtime image. The release follows the independent approval and verification workflow.

Each draft edits one UTF-8 Python file up to 1 MiB. Its commits live in the configured Git repository under `workbench/drafts/<draft-id>`. The API writes these branches using a temporary index, leaving the checked-out files and staged changes intact. A shared deployment can use a writable bare Git repository. Keep the draft branches available to the worker and retain them while release manifests or code links reference their commits.

If an author saves from an older revision, Git keeps the newer branch tip and the workbench reports a conflict. Copy pending edits before reloading the draft to reconcile them with the latest commit.

## Verify a PySpark release

The application reads committed files from its own Git checkout by default. Set `ETL_GIT_REPOSITORY` for both the API and worker to use a different local checkout or mirror.

1. On a technical requirement, use **Link Git Code** to record a full commit SHA, a file path, and a line range. Open the link to inspect the exact committed lines.
2. In **Releases**, create a candidate with a version, PySpark job, CSV input, expected JSONL output, and a local Spark image ID. The manifest captures the commit, file digests, verifier fingerprint, and requirement links at that commit.
3. A different operator with the approver role reviews the manifest and selects **Approve for Verification**. The release records both operator names, their timestamps, and the approved manifest fingerprint.
4. A validator selects **Queue Fixture Verification**. The **Verification requests** section tracks status as the worker runs the check. The check and its outcome appear in **Verification history**.

After upgrading, an author can open an earlier release and select **Submit for Independent Approval**. The prior approval date and verification history remain visible. Verification, batch execution, and scheduled dispatch require independent approval. A passing fixture check for the same manifest remains eligible after the new approval.

For the synthetic example, use the three paths in `examples/` and the output of `git rev-parse HEAD` after checking out a commit containing those files. The worker requires a Linux Docker host and a Spark image with Python and `spark-submit`. Pull and inspect the image on that host, then start the worker from the workbench checkout with the same database and Git settings as the API.

```sh
docker pull spark:4.3.0-python3
docker image inspect --format '{{.Id}}' spark:4.3.0-python3
uv run --locked python -m etl_workbench.worker
```

The worker processes fixture checks, validation scripts, manual batches, and scheduled runs. Use `--once` to process at most one ready request. The queue keeps requester, timestamps, status, and the linked check or run. Identical outstanding manual requests reuse one queue entry. Use **Cancel Request** while a request is queued. An interrupted request can be submitted again after its execution window expires.

A verification job defines `transform(spark, source_path)` and returns a Spark DataFrame. The verifier launches the approved single-file job with its CSV input, no network, read-only mounts, and bounded resources. It compares the returned JSON rows to the approved expected fixture, ignoring row order and retaining duplicate counts. Verification files are limited to 1 MiB each and fixture output to 10,000 rows. Use reviewed code and synthetic fixtures in this local workflow.

## Review and promote releases

Configure one named Git remote in the API checkout or bare repository. Give the API host Git read access and permission to create review branches and production tags. Use the host's Git credential helper or SSH identity.

```sh
git -C "$ETL_GIT_REPOSITORY" remote add release-host git@git.example.org:team/pipelines.git
export ETL_GIT_REVIEW_REMOTE=release-host
export ETL_GIT_REVIEW_TARGET=main
export ETL_GIT_REVIEW_WEB_URL=https://git.example.org/team/pipelines
```

`ETL_GIT_REVIEW_TARGET` defaults to `main`. Set branch protection and required reviews on that branch in the Git host. The optional web URL enables a link to the host's comparison page.

1. Open **Remote review and production** on a release and select **Publish Review Branch**. The remote branch `workbench/review/<release-id>` points to the release's exact Git commit.
2. Review and merge that branch on the Git host. Use a merge strategy that preserves the release commit as an ancestor of the target. A squash or rebase that replaces the commit SHA requires a new release for the rewritten commit.
3. After independent workbench approval and passing fixture verification, an operator selects **Check Review and Promote**. The workbench checks the remote target and creates the annotated tag `workbench/production/<release-id>` at the original release commit.

The production tag carries the manifest fingerprint, qualifying fixture check, and reviewed target tip. The workbench records the publisher, promoter, and timestamps. The app creates refs once and retries use the original evidence. Protect the production tag namespace on the Git host and configure deployment automation to consume those tags.

## Run a production deployment

1. In **Production**, select a promoted release and choose **Activate in Production**. The API confirms the remote production tag matches the promotion record. Each activation pins the tag object, Git commit, manifest fingerprint, and original passing fixture check.
2. Select a landed batch from the feature and choose **Queue Production Run**. Start a production worker with the same database settings and access to the pinned Git commit and Spark image.

```sh
uv run --locked python -m etl_workbench.worker --profile production
```

The **Production** view shows deployment history, production requests, run details, and output for the active deployment. Activate an earlier promoted release to roll back the selection, then queue a batch to publish output for that new deployment record. A worker rejects a request for a deployment that was replaced before the request started. A run already underway stays linked to its original deployment and remains available in run history after it finishes.

The production worker handles manual batches and production schedules. Default workers continue to run fixture checks, development batches, and development schedules. The profiles share landed batches, workspace access, quality evidence, and Iceberg storage. Quality findings and archived production outputs carry the deployment ID.

## Run a development batch

1. Open a feature’s **Pipeline** tab and land a UTF-8 CSV file such as `examples/customers.csv`. The **Raw data** panel previews the landed snapshot. Uploading the same bytes to the same feature reuses that batch.
2. Select a raw batch and a release that passed fixture verification. Select **Queue Batch Run**.
3. **Manual batch requests** shows the status and run number. A successful run publishes to **Curated data**. Run details show the raw fingerprint, release manifest, Git commit, runtime image, qualifying verification, and output fingerprint. You can reopen any successful run’s output.

The newest successful attempt in launch order is the current publication. A failed or interrupted attempt leaves the prior publication visible. Each retry has a separate run record and uses the same immutable raw batch if selected again.

This development pipeline stores whole-batch snapshots in the application database. CSV input is limited to 1 MiB, the isolated job is limited to 10,000 output rows, and the browser previews up to 100 rows and 50 columns. Use synthetic data for local development.

## Design and preview field mappings

1. Open **Mappings** in a feature. Optionally create a reference lookup with source and mapped values. Use **Create Lookup Version** to copy the entries into a new version.
2. Create a mapping version with target fields in the order expected by the PySpark job. Each target can copy, trim, change case, or look up a source field. For a lookup, select a version and choose whether unmatched values fail, stay as supplied, or become blank.
3. Select a landed CSV batch and click **Raw Input** or **Mapped Output** to inspect the corresponding node. The mapped node evaluates the complete batch and displays a bounded table preview.
4. Choose the saved mapping in **New Release**. The manifest pins its field rules, exact lookup values, and evaluator fingerprint. The same mapping runs on the fixture before Spark verification and on each landed batch before Spark execution.

Mapping and reference versions belong to a feature. Each mapping emits ordered CSV text fields for the job’s input schema. Refreshing a lookup requires a new mapping and release to apply it to runs. Selecting Raw CSV input sends the input directly to the job.

## Inspect the flow of a pipeline run

In **Pipeline** or **Production**, expand a run and choose **Inspect Run Flow**. Select a stage to preview the rows and see its fingerprint. The flow follows the landed CSV, the exact mapped CSV handed to PySpark, the candidate rows, data quality results, and the curated output for that run.

The **Quality Checks** stage shows rule severity and violation counts alongside the candidate. A blocking finding leaves the candidate available for inspection and keeps the prior successful publication current. Releases using raw CSV skip the mapping stage. Releases without a quality policy skip quality checks.

Migration `0020` adds stage capture for new attempts. Mapped input is saved when an attempt finishes, including when Spark fails after receiving the mapped input. Earlier runs show saved raw and output snapshots where available and mark the uncaptured stages.

## Schedule pipelines

Open **Schedule** in a feature and choose a verified release, a fixed source batch or **Latest landed batch**, and an interval in minutes. The first automatic request becomes due one interval after enabling the schedule. Higher priority requests dispatch first among work that is ready.

Select upstream features and a maximum publication age to gate a request. The worker checks each upstream feature’s current successful publication for freshness and records the qualifying run IDs. The scheduled job reads the selected source batch from its own feature.

The same execution worker processes schedules. Use **Run Now** to initiate a run with the saved schedule settings, **Cancel Request** to cancel queued work, and **Refresh schedule** to see the result and the linked Pipeline run. Pausing cancels queued automatic requests.

The development worker uses UTC intervals, coalesces overdue slots, and allows one outstanding scheduled or manual request per feature. A queued request keeps the release, batch selection policy, dependency rules, and priority it received when submitted. Configuration edits apply to later requests.

In **Production**, expand **Production schedule** to set an interval, priority, source batch policy, and upstream dependencies. The production worker picks the active deployment when it queues each request. **Run Now** submits one request with the saved settings, even while the interval is paused. **Pause Schedule** cancels queued automatic requests, and **Cancel Request** cancels an individual queued request.

Each production dependency requires a fresh successful output from the upstream feature's active deployment. The dispatch records the upstream run IDs and the deployment selected for its own run. A deployment change before launch fails the superseded request. Subsequent requests use the new deployment, and already-running jobs keep their original deployment and output history.

## Stop an active pipeline run

Operators can select **Stop Run** in a running attempt's details in **Pipeline** or **Production**, or on its request in **Schedule**. **Stopping** means the workbench recorded the request and the worker is handling it. **Stopped** means the worker acknowledged it. Run details retain the requesting operator and timestamp.

The worker removes the run's Spark container and prevents a stopped attempt from publishing. The prior successful output remains available. A stop applies to one attempt. Use **Pause Schedule** to suspend future automatic requests. **Cancel Request** handles work still in the queue.

Apply migration `0021` before upgrading the workers and API. Attempts started by an upgraded worker support active stops.

## Archive datasets in Iceberg

The development lakehouse uses a local Iceberg SQL catalog and Parquet warehouse. The sync worker copies immutable landed batches and successful curated outputs from the application database into one raw and one curated table per feature. Each batch or run has its own snapshot and fingerprint. The **Lakehouse** tab previews those snapshots and links each curated output to its raw input and pipeline release.

Install the optional dependencies and use the same warehouse directory and database settings for the API and sync worker.

```sh
uv sync --locked --group lakehouse
export ETL_LAKEHOUSE_DIR="$PWD/.lakehouse"
uv run --locked --group lakehouse uvicorn etl_workbench.main:app --port 8765
```

In a second terminal, use the feature’s sync command from the **Lakehouse** tab. Export the same `ETL_LAKEHOUSE_DIR` there. Add `--watch` for continuous sync. A retry can recover an Iceberg commit even if the application stopped before recording it.

Tables use a stable record envelope so CSV header changes retain their history. Filter by `artifact_key` and `row_number > 0` for data rows serialized as JSON. Row zero preserves the exact original CSV in `source_csv` for raw batches and gives empty curated outputs an addressable snapshot. This development configuration runs the API and sync worker on the same host.

## Check curated output and triage findings

1. Open **Data Quality** in a feature and create a policy version. Add required-value, unique-value, allowed-text, or minimum-row checks. Optionally link each rule to a technical requirement. Choose whether a violation creates a warning or blocks publication.
2. Select the saved policy in **New Release**. The manifest freezes the rule definitions and evaluator fingerprint. A blocking rule must pass fixture verification before the release becomes eligible for execution.
3. Run a batch and refresh **Data Quality**. Warning findings allow publication. Blocking findings leave the earlier successful publication visible and retain the failed candidate for investigation.
4. Open a finding to inspect the rule, release, run, candidate fingerprint, and up to 20 sample rows. Follow the linked requirement or open the available Iceberg snapshots. Assign the finding, track its status, and add a resolution note when closing it.

Required checks flag missing, null, and whitespace-only values. Unique checks ignore nulls and flag repetitions beyond the first occurrence. Allowed-text checks use exact, case-sensitive comparisons. The Lakehouse sync archives successful curated runs. Evidence for a blocked candidate is served from the application database.

## Ingest ordered CSV deliveries

Open **Ingestion** in a feature and create a source. Its starting checkpoint is the last position already acknowledged by the sender. Submit the next numbered CSV and use **Open in Pipeline** to inspect or process an accepted batch.

- The first accepted delivery establishes the header. Later deliveries compare the exact column names and order.
- A changed header holds the file for review. Inspect the preview and the added, removed, or reordered fields. Approval records a schema version and lands the file. Rejection records the decision and leaves that position open for a corrected delivery.
- Acceptance records the raw batch, receipt, and checkpoint in one application database transaction. Replaying identical bytes at the same position returns the original receipt. New positions can reuse an existing raw batch when their bytes match.
- The checkpoint tracks file acceptance. Pipeline runs and Iceberg archiving have their own status and can operate on an accepted batch.

The upload API uses the source ID shown in the Ingestion tab and accepts a `text/csv` request body.

```sh
SOURCE_ID=replace-with-source-id
curl --fail-with-body -H "Authorization: Bearer $OPERATOR_TOKEN" \
  -H 'Content-Type: text/csv' --data-binary @examples/customers.csv \
  "http://127.0.0.1:8765/api/ingestion/sources/$SOURCE_ID/batches?sequence=1&filename=customers.csv"
```

This slice supports numbered CSV files up to 1 MiB. Field changes are reviewed as CSV header changes. Each accepted delivery is available through the existing batch pipeline.

## Extract keyed changes from PostgreSQL

Create a **Managed PostgreSQL feed** in **Ingestion**. Choose a connection key, database schema, feed table, and row key column. The worker reads the DSN from `ETL_SOURCE_<CONNECTION_KEY>_DSN`. For example, use `ETL_SOURCE_CUSTOMERS_DSN` for connection key `CUSTOMERS`. Use a database account with read access to the feed.

The producer supplies one JSON delivery per consecutive sequence starting at 1. The first delivery builds the initial keyed snapshot. For example, with key column `customer_id`:

```sql
CREATE TABLE public.customer_changes (
    sequence integer PRIMARY KEY,
    payload jsonb NOT NULL
);

INSERT INTO public.customer_changes VALUES
(1, '{"columns":["customer_id","country"],"changes":[{"op":"upsert","key":"C-001","values":{"customer_id":"C-001","country":"GB"}}]}'),
(2, '{"columns":["customer_id","country"],"changes":[{"op":"upsert","key":"C-001","values":{"customer_id":"C-001","country":"IN"}},{"op":"delete","key":"C-002"}]}');
```

Run the command displayed for the source, or add `--watch` to poll continuously using the same application database:

```sh
SOURCE_ID=replace-with-source-id
uv run --locked python -m etl_workbench.extract_source "$SOURCE_ID" --watch
```

Each upsert carries a full text row. The worker applies changes in delivery order, replaces rows with the same key, and treats deletes of absent keys as successful no-ops. It checks only the next sequence so a gap waits for the missing delivery. Every accepted delivery lands a complete CSV snapshot. The receipt preserves the source payload fingerprint and operation counts alongside the CSV fingerprint. Use **Source Changes** to review the saved delivery and **Open in Pipeline** to process that batch.

Header changes use the existing review queue. Carried-forward rows retain common columns, use blank values for newly added columns, and drop removed columns in the candidate snapshot. Review approval advances the checkpoint. Rejected deliveries can be corrected at the same source position. Source JSON and each materialized CSV are limited to 1 MiB.

## Query landed and curated snapshots

Open **Queries** in a feature and select a landed batch or a successful curated run, including production output. Expand **Snapshot columns** to see the SQL column names. Columns that differ only in case receive distinct aliases so both can be queried.

```sql
SELECT country, count(*) AS row_count
FROM snapshot
GROUP BY country
ORDER BY country
```

The workbench materializes one snapshot in an isolated SQLite database and runs a single read-only statement. Queries support filters, aggregations, nonrecursive CTEs, and selected SQLite functions. Landed CSV values are text. Curated values retain their scalar types, and nested values are available as JSON text.

Authors can save named SQL queries for the feature and update them from the editor. The editor detects concurrent updates. Any signed-in user can run a preview. Query history shows the executed SQL, actor, selected snapshot and fingerprint, and returned row count. Select **Load Query and Snapshot** to reproduce a preview.

Previews support snapshots up to 256 columns and one million cells. A result returns up to 100 rows or 256 KiB, whichever comes first. Queries also have a time and execution-step budget. The workbench stores the preview metadata in history.

## Run SQL checks for validation

Save a query in **Queries** that returns exactly one nonnegative integer in one row. For example, count rows that violate a requirement and expect zero.

In **Validation Epic → Script Execution → SQL validation**, select **New SQL Check**. Pin a saved query revision, set the expected count, and link the check to one or more technical requirements from the same feature. Edits to the saved query leave the pinned SQL intact.

Select a check and a landed or successful curated snapshot, then choose **Run SQL Check**. An equal count passes and a different count fails. An execution error or invalid result shape records a blocked outcome. Evidence includes the outcome, count when available, operator, timestamp, and exact snapshot fingerprint. The check uses the same read-only SQL engine and execution limits as snapshot previews.

A validator runs checks on demand. Script Plan continues to capture status and brief completion notes.

## Run Python and PySpark validation scripts

Use the local Spark image from the fixture verification setup. Set `ETL_VALIDATION_IMAGE_ID` to its full image ID in both the API and development worker environments. Both services need the committed files available in their configured Git repository.

```sh
export ETL_VALIDATION_IMAGE_ID="$(docker image inspect --format '{{.Id}}' spark:4.3.0-python3)"
uv run --locked python -m etl_workbench.worker --profile development
```

1. Commit a UTF-8 Python file in Git or create and commit it in **Code**. Use **Add as Test Script** from the committed draft, or select **Committed Git file** in **Validation Epic → Script Execution → Add Test Script** and enter the commit SHA and file path. Select Python or PySpark and link the script to technical requirements.
2. An independent approver opens that script, reviews its source and execution manifest, and selects **Approve Script**. The script pins the source digest, harness, and runtime image. Submit a new script entry to review another revision or use a changed runtime image or harness.
3. A validator opens the approved script, chooses a landed batch or successful curated snapshot, and selects **Queue Script Run**. The development worker verifies the source and input fingerprints and runs the script in an isolated Docker container. The input is the original CSV for a landed batch or canonical JSON Lines for curated output. Detect the file format from the path if a script supports both.
4. **Run History** shows status and evidence, including the snapshot fingerprint, commit, requester, and timestamps. Cancel a request while it is queued. A true return passes, a false return records a failed validation, and execution or integrity errors record a blocked outcome. The worker retains the outcome and metadata from the script without collecting its logs as application evidence.

A Python script defines `validate(source_path)`. For example, this script checks a landed CSV for blank country values.

```python
import csv


def validate(source_path):
    with open(source_path, newline="", encoding="utf-8-sig") as source:
        return all(row["country"].strip() for row in csv.DictReader(source))
```

A PySpark script defines `validate(spark, source_path)`. For a curated output, read the source with `spark.read.json(source_path)` and return a boolean result. Each script runs as one file with imports available in the pinned image.

## Sign off on Final Review

Open **Validation Epic → Final Review** to see each technical requirement with its linked validation and latest recorded outcome. Reviewers can inspect the script or query revision, run details, and snapshot fingerprint where available. For a committed Python or PySpark script, the review uses the worker result.

Sign-off requires at least one technical requirement, linked validation for every technical requirement, a passing latest result for each linked validation, and all Script Findings marked complete. Queued, cancelled, and interrupted requests remain visible in Run History. A recorded worker result enters the review once the worker finishes.

A validator can enter a short note and choose **Sign Off**. The workbench completes Final Review and stores the reviewer, timestamp, note, and the exact evidence reviewed. **Sign-off history** displays the 20 most recent sign-offs and their saved evidence. Adding a requirement or check, recording a new result, or changing a Script Finding moves a signed review back to In Progress. A validator can also choose **Reopen Review**. Earlier sign-offs remain available in history. After migration `0019`, a legacy completion displays a **Previously marked complete** badge and can be signed off with current evidence.

## Verify the application

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
npm --prefix web run build
```

## Architecture

- `etl_workbench/` contains the FastAPI API, SQLAlchemy models, and request validation.
- `migrations/` contains the Alembic schema history.
- `web/` contains the React/TypeScript workspace.
- `tests/` exercises the API against a freshly migrated database.
