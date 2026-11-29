"""Container entry point copied as a standalone script by the release verifier."""

import importlib.util
import sys
from pathlib import Path

if __name__ == "__main__":
    from pyspark.sql import DataFrame, SparkSession

    job_path, input_path, maximum_rows = sys.argv[1:]
    spec = importlib.util.spec_from_file_location("approved_job", Path(job_path))
    if spec is None or spec.loader is None:
        raise ValueError("Could not load the approved PySpark module.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    spark = (
        SparkSession.builder.appName("ETL Workbench Verification")
        .config("spark.sql.jsonGenerator.ignoreNullFields", "false")
        .getOrCreate()
    )
    try:
        result = module.transform(spark, input_path)
        if not isinstance(result, DataFrame):
            raise TypeError("The transform must return a PySpark DataFrame.")
        rows = result.limit(int(maximum_rows) + 1).toJSON().collect()
        payload = "[" + ",".join(rows) + "]"
    finally:
        spark.stop()
    print("WORKBENCH_RESULT " + payload, flush=True)
