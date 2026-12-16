"""Contrôles qualité automatiques : chaque règle marque les lignes en erreur ; elles partent en quarantaine.

Une règle = (nom, expression SQL vraie si la ligne est VALIDE).
Les lignes valides vont en curated, les autres dans quarantine/<dataset> avec la liste des règles violées.
"""
from __future__ import annotations

from dataclasses import dataclass

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


@dataclass
class QualityResult:
    dataset: str
    total: int
    valid: int
    rejected: int
    failures_by_rule: dict[str, int]

    @property
    def pass_rate(self) -> float:
        return round(100.0 * self.valid / self.total, 2) if self.total else 100.0


def check(df: DataFrame, dataset: str, rules: dict[str, str], unique_key: list[str] | None = None) -> tuple[DataFrame, DataFrame, QualityResult]:
    checked = df
    rule_cols = []
    for name, condition in rules.items():
        col = f"_ok_{name}"
        checked = checked.withColumn(col, F.coalesce(F.expr(condition), F.lit(False)))
        rule_cols.append((name, col))
    if unique_key:
        w = Window.partitionBy(*unique_key).orderBy(*unique_key)
        checked = checked.withColumn("_dup_rank", F.row_number().over(w)).withColumn("_ok_unique", F.col("_dup_rank") == 1).drop("_dup_rank")
        rule_cols.append(("unique_" + "_".join(unique_key), "_ok_unique"))

    failed_rules = F.array_compact(F.array(*[F.when(~F.col(c), F.lit(n)) for n, c in rule_cols]))
    checked = checked.withColumn("_failed_rules", failed_rules).cache()

    ok_cols = [c for _, c in rule_cols]
    valid = checked.where(F.size("_failed_rules") == 0).drop("_failed_rules", *ok_cols)
    rejected = (
        checked.where(F.size("_failed_rules") > 0)
        .drop(*ok_cols)
        .withColumn("_rejected_at", F.current_timestamp())
    )
    agg = checked.select(*[F.sum(F.when(~F.col(c), 1).otherwise(0)).alias(n) for n, c in rule_cols], F.count("*").alias("_total")).collect()[0]
    total = agg["_total"]
    n_rejected = rejected.count()
    result = QualityResult(dataset, total, total - n_rejected, n_rejected, {n: int(agg[n] or 0) for n, _ in rule_cols})
    return valid, rejected, result
