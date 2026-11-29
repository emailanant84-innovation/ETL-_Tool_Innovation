"""Standalone entry point for an approved single-file validation program."""

import importlib.util
import sys

if __name__ == "__main__":
    runtime, script_path, source_path = sys.argv[1:]
    spec = importlib.util.spec_from_file_location("approved_validation", script_path)
    if spec is None or spec.loader is None:
        raise ValueError("Could not load the approved validation script.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    if runtime == "pyspark":
        from pyspark.sql import SparkSession

        spark = SparkSession.builder.appName("ETL Workbench Validation").getOrCreate()
        try:
            result = module.validate(spark, source_path)
        finally:
            spark.stop()
    else:
        result = module.validate(source_path)
    if type(result) is not bool:
        raise TypeError("The validation script must return a bool.")
    print("WORKBENCH_VALIDATION " + ("passed" if result else "failed"), flush=True)
