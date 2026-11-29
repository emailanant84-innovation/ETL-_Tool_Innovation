from pyspark.sql import functions as F


def transform(spark, source_path):
    rows = (
        spark.read.option("header", True)
        .schema("customer_id string, country string")
        .csv(source_path)
    )
    return rows.where(F.length(F.trim("customer_id")) > 0).select(
        F.trim("customer_id").alias("customer_id"),
        F.upper(F.trim("country")).alias("country"),
    )
