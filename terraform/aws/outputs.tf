output "vpc_id" { value = aws_vpc.principal.id }
output "subredes_publicas" { value = aws_subnet.publica[*].id }
output "subredes_app" { value = aws_subnet.app[*].id }
output "subredes_datos" { value = aws_subnet.datos[*].id }
output "bucket_datalake" { value = aws_s3_bucket.datalake.bucket }
output "endpoint_postgres" { value = aws_db_instance.postgres.address }
