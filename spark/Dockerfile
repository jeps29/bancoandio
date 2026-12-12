# Imagen de Spark del proyecto: Spark 3.5.3 oficial + conector S3A (para leer/escribir en MinIO)
# + el job de conciliación + el generador del dataset.
#   docker build -f spark/Dockerfile -t banco/spark:2.0 .
FROM apache/spark:3.5.3-scala2.12-java17-python3-ubuntu
USER root
# Spark 3.5.3 trae Hadoop 3.3.4 -> hadoop-aws 3.3.4 + el SDK de AWS con el que fue compilado
ADD --chmod=644 https://repo1.maven.org/maven2/org/apache/hadoop/hadoop-aws/3.3.4/hadoop-aws-3.3.4.jar /opt/spark/jars/
ADD --chmod=644 https://repo1.maven.org/maven2/com/amazonaws/aws-java-sdk-bundle/1.12.262/aws-java-sdk-bundle-1.12.262.jar /opt/spark/jars/
COPY spark/jobs/conciliacion.py /opt/jobs/conciliacion.py
COPY data/generar_dataset.py /opt/jobs/generar_dataset.py
RUN mkdir -p /tmp/salida && chown -R spark:spark /opt/jobs /tmp/salida
USER spark
