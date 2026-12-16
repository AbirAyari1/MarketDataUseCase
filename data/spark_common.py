"""Session Spark commune (streaming et jobs Lakehouse) : Kafka, Delta Lake, stockage objet S3 (SeaweedFS).

Sous Windows : Java 17 et winutils (HADOOP_HOME) sont positionnés ici pour que les jobs se lancent
avec un simple `python data/...py`.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "data"))

TOOLS = Path(os.environ.get("MIT_TOOLS", r"C:\Users\ASUS\mit-tools"))
CHECKPOINTS = TOOLS / "checkpoints"
LAKE = "s3a://lakehouse"

# Copie des .jar résolus par Ivy au dernier démarrage (voir _classpath_from_cache) et la clé des dépendances.
SPARK_JARS = TOOLS / "spark-jars"
SPARK_JARS_KEY = SPARK_JARS / "dependencies.txt"

SPARK_VERSION = "4.2.0"
HADOOP_VERSION = "3.5.0"


def _windows_env() -> None:
    if os.name != "nt":
        return
    import winreg  # noqa: PLC0415

    if "JAVA_HOME" not in os.environ or not Path(os.environ["JAVA_HOME"]).exists():
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment") as key:
            os.environ["JAVA_HOME"] = winreg.QueryValueEx(key, "JAVA_HOME")[0].rstrip("\\")
    os.environ.setdefault("HADOOP_HOME", str(TOOLS / "hadoop"))
    os.environ["PATH"] = f"{os.environ['JAVA_HOME']}\\bin;{os.environ['HADOOP_HOME']}\\bin;{os.environ['PATH']}"
    # PYSPARK_DRIVER_PYTHON n'est pas défini : les scripts .cmd de Spark le lisent sans guillemets
    # et cassent sur les espaces du chemin "Data Use Case".
    os.environ["PYSPARK_PYTHON"] = sys.executable


def spark_session(app_name: str, shuffle_partitions: int = 4, memory: str = "1g"):
    _windows_env()
    from delta import configure_spark_with_delta_pip  # noqa: PLC0415
    from pyspark.sql import SparkSession  # noqa: PLC0415

    builder = (
        SparkSession.builder.master(os.environ.get("SPARK_MASTER", "local[4]"))
        .appName(app_name)
        .config("spark.driver.memory", memory)
        # Sous Windows le nom de machine peut mal se résoudre : on fixe le driver en local
        .config("spark.driver.host", "127.0.0.1")
        .config("spark.driver.bindAddress", "127.0.0.1")
        .config("spark.sql.shuffle.partitions", shuffle_partitions)
        .config("spark.sql.session.timeZone", "UTC")
        .config("spark.ui.showConsoleProgress", "false")
        # Delta Lake
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        .config("spark.databricks.delta.schema.autoMerge.enabled", "false")
        # Stockage objet S3 (SeaweedFS) via s3a
        .config("spark.hadoop.fs.s3a.endpoint", os.environ["S3_ENDPOINT"])
        .config("spark.hadoop.fs.s3a.access.key", os.environ["S3_ACCESS_KEY"])
        .config("spark.hadoop.fs.s3a.secret.key", os.environ["S3_SECRET_KEY"])
        .config("spark.hadoop.fs.s3a.path.style.access", "true")
        .config("spark.hadoop.fs.s3a.connection.ssl.enabled", "false")
        .config("spark.hadoop.fs.s3a.endpoint.region", "us-east-1")
        .config("spark.hadoop.fs.s3a.impl", "org.apache.hadoop.fs.s3a.S3AFileSystem")
        .config("spark.hadoop.fs.s3a.aws.credentials.provider", "org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider")
    )
    packages = [
        f"org.apache.spark:spark-sql-kafka-0-10_2.13:{SPARK_VERSION}",
        f"org.apache.hadoop:hadoop-aws:{HADOOP_VERSION}",
        "org.postgresql:postgresql:42.7.4",
    ]
    key = _classpath_key(packages)
    jars = _classpath_from_cache(key)
    if jars:
        # Mode local : l'exécuteur tourne DANS la JVM du driver. Avec spark.jars.packages, il recopie pourtant
        # chaque .jar (44, dont le SDK AWS de ~600 Mo) depuis le serveur de fichiers du driver vers un dossier
        # temporaire, à chaque démarrage. Sous Windows cette copie se fige parfois (0 octet, sans délai max) et le
        # démarrage ne finit jamais (avec des NPE « idWithoutTopologyInfo » dans le heartbeat). Les .jar mis sur
        # le classpath du driver sont déjà visibles de l'exécuteur : rien à copier.
        # Un seul chemin avec joker (dossier dédié) : une liste séparée par « ; » casse les scripts .cmd de Spark.
        builder = builder.config("spark.driver.extraClassPath", jars)
        spark = builder.getOrCreate()
    else:
        spark = configure_spark_with_delta_pip(builder, extra_packages=packages).getOrCreate()
        _save_classpath(key, spark.sparkContext.getConf().get("spark.jars", ""))
    spark.sparkContext.setLogLevel("WARN")
    return spark


def _classpath_key(packages: list[str]) -> str:
    from importlib.metadata import version  # noqa: PLC0415

    return f"delta-spark=={version('delta-spark')};" + ",".join(packages)


def _classpath_from_cache(key: str) -> str | None:
    """Dossier des .jar du dernier démarrage (« …/spark-jars/* »), si les dépendances n'ont pas changé.
    Sinon None : Ivy résout à nouveau (premier démarrage, changement de version) et le dossier est refait."""
    if not SPARK_JARS_KEY.exists() or SPARK_JARS_KEY.read_text(encoding="utf-8").strip() != key:
        return None
    if not any(SPARK_JARS.glob("*.jar")):
        return None
    return str(SPARK_JARS / "*")


def _artifact(jar_name: str) -> str:
    """« jackson-core-2.13.5.jar » → « jackson-core » (nom sans version)."""
    import re  # noqa: PLC0415

    return re.sub(r"-\d[\w.\-]*\.jar$", "", jar_name)


def _save_classpath(key: str, spark_jars: str) -> None:
    import shutil  # noqa: PLC0415
    from urllib.parse import unquote, urlparse  # noqa: PLC0415

    paths = []
    for uri in filter(None, spark_jars.split(",")):
        path = unquote(urlparse(uri).path)
        if os.name == "nt" and path.startswith("/") and path[2:3] == ":":
            path = path[1:]  # file:///C:/... → C:/...
        paths.append(Path(path))
    if not paths or not all(p.is_file() for p in paths):
        return
    SPARK_JARS.mkdir(parents=True, exist_ok=True)
    for old in SPARK_JARS.glob("*.jar"):
        old.unlink()
    # Le classpath du driver passe AVANT les .jar de Spark : une bibliothèque que Spark fournit déjà (Jackson,
    # Parquet, log4j…) le remplacerait par une autre version et le casserait. On ne garde que ce qui manque à
    # Spark, comme avec spark.jars, où la version de Spark gagne toujours.
    import pyspark  # noqa: PLC0415

    provided = {_artifact(j.name) for j in (Path(pyspark.__file__).parent / "jars").glob("*.jar")}
    for p in paths:
        if _artifact(p.name.split("_", 1)[-1]) not in provided:
            shutil.copy2(p, SPARK_JARS / p.name)
    SPARK_JARS_KEY.write_text(key, encoding="utf-8")


def pg_conninfo(user_env: str = "STREAMING", default_user: str = "streaming_svc") -> str:
    import psycopg  # noqa: PLC0415

    return psycopg.conninfo.make_conninfo(
        host=os.environ["PG_HOST"],
        port=os.environ["PG_PORT"],
        dbname=os.environ["PG_DATABASE"],
        user=os.environ.get(f"{user_env}_DB_USER", default_user),
        password=os.environ[f"{user_env}_DB_PASSWORD"],
    )
