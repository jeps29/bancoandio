# Diseño de referencia en AWS (Infraestructura como Código) para llevar el prototipo a producción.
# Topología: VPC 10.20.0.0/16 en 2 zonas de disponibilidad (AZ)
#   - 2 subredes PÚBLICAS  : ALB (balanceador) y NAT Gateways
#   - 2 subredes PRIVADAS de aplicación : nodos EKS (microservicios y Spark)
#   - 2 subredes PRIVADAS de datos      : RDS PostgreSQL Multi-AZ y ElastiCache Redis (sin ruta a Internet)
# Este archivo NO se aplica en la demo (genera costo); sirve para justificar el diseño y estimar costos.
#   terraform init && terraform plan
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 5.80" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { Proyecto = "banco-andino", Entorno = var.entorno, Curso = "servicios-cloud" } }
}

data "aws_availability_zones" "disponibles" { state = "available" }

locals {
  azs            = slice(data.aws_availability_zones.disponibles.names, 0, 2)
  subred_publica = ["10.20.0.0/24", "10.20.1.0/24"]
  subred_app     = ["10.20.10.0/23", "10.20.12.0/23"]
  subred_datos   = ["10.20.20.0/24", "10.20.21.0/24"]
}

# ---------------- Red ----------------
resource "aws_vpc" "principal" {
  cidr_block           = "10.20.0.0/16"
  enable_dns_hostnames = true
  enable_dns_support   = true
  tags                 = { Name = "vpc-banco-andino" }
}

resource "aws_internet_gateway" "igw" {
  vpc_id = aws_vpc.principal.id
  tags   = { Name = "igw-banco-andino" }
}

resource "aws_subnet" "publica" {
  count                   = 2
  vpc_id                  = aws_vpc.principal.id
  cidr_block              = local.subred_publica[count.index]
  availability_zone       = local.azs[count.index]
  map_public_ip_on_launch = false
  tags = { Name = "publica-${local.azs[count.index]}", "kubernetes.io/role/elb" = "1" }
}

resource "aws_subnet" "app" {
  count             = 2
  vpc_id            = aws_vpc.principal.id
  cidr_block        = local.subred_app[count.index]
  availability_zone = local.azs[count.index]
  tags = { Name = "privada-app-${local.azs[count.index]}", "kubernetes.io/role/internal-elb" = "1" }
}

resource "aws_subnet" "datos" {
  count             = 2
  vpc_id            = aws_vpc.principal.id
  cidr_block        = local.subred_datos[count.index]
  availability_zone = local.azs[count.index]
  tags              = { Name = "privada-datos-${local.azs[count.index]}" }
}

# Un NAT Gateway por AZ: sin punto único de falla en la salida a Internet de la capa de aplicación.
resource "aws_eip" "nat" {
  count  = 2
  domain = "vpc"
}

resource "aws_nat_gateway" "nat" {
  count         = 2
  allocation_id = aws_eip.nat[count.index].id
  subnet_id     = aws_subnet.publica[count.index].id
  tags          = { Name = "nat-${local.azs[count.index]}" }
  depends_on    = [aws_internet_gateway.igw]
}

resource "aws_route_table" "publica" {
  vpc_id = aws_vpc.principal.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.igw.id
  }
  tags = { Name = "rt-publica" }
}

resource "aws_route_table_association" "publica" {
  count          = 2
  subnet_id      = aws_subnet.publica[count.index].id
  route_table_id = aws_route_table.publica.id
}

resource "aws_route_table" "app" {
  count  = 2
  vpc_id = aws_vpc.principal.id
  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.nat[count.index].id
  }
  tags = { Name = "rt-app-${local.azs[count.index]}" }
}

resource "aws_route_table_association" "app" {
  count          = 2
  subnet_id      = aws_subnet.app[count.index].id
  route_table_id = aws_route_table.app[count.index].id
}

# Subredes de datos: tabla SIN ruta 0.0.0.0/0 (aisladas de Internet).
resource "aws_route_table" "datos" {
  vpc_id = aws_vpc.principal.id
  tags   = { Name = "rt-datos-aislada" }
}

resource "aws_route_table_association" "datos" {
  count          = 2
  subnet_id      = aws_subnet.datos[count.index].id
  route_table_id = aws_route_table.datos.id
}

# Acceso privado a S3 (data lake) sin pasar por Internet ni NAT.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.principal.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = concat(aws_route_table.app[*].id, [aws_route_table.datos.id])
}

# ---------------- Grupos de seguridad (equivalen a las NetworkPolicies) ----------------
resource "aws_security_group" "alb" {
  name   = "sg-alb-publico"
  vpc_id = aws_vpc.principal.id
  ingress {
    description = "HTTPS desde Internet"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = [aws_vpc.principal.cidr_block]
  }
}

resource "aws_security_group" "app" {
  name   = "sg-nodos-app"
  vpc_id = aws_vpc.principal.id
  ingress {
    description     = "Trafico solo desde el ALB"
    from_port       = 30000
    to_port         = 32767
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }
  ingress {
    description = "Trafico entre nodos del cluster"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    self        = true
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "datos" {
  name   = "sg-datos"
  vpc_id = aws_vpc.principal.id
  ingress {
    description     = "PostgreSQL desde la capa de aplicacion"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
  ingress {
    description     = "Redis desde la capa de aplicacion"
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [aws_security_group.app.id]
  }
}

# ---------------- Almacenamiento ----------------
# Objetos: data lake de transacciones y logs de auditoría (cifrado, versionado, sin acceso público)
resource "aws_s3_bucket" "datalake" {
  bucket_prefix = "banco-andino-datalake-"
  force_destroy = var.entorno != "produccion"
}

resource "aws_s3_bucket_versioning" "datalake" {
  bucket = aws_s3_bucket.datalake.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "datalake" {
  bucket = aws_s3_bucket.datalake.id
  rule {
    apply_server_side_encryption_by_default { sse_algorithm = "aws:kms" }
  }
}

resource "aws_s3_bucket_public_access_block" "datalake" {
  bucket                  = aws_s3_bucket.datalake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "datalake" {
  bucket = aws_s3_bucket.datalake.id
  rule {
    id     = "logs-auditoria-a-almacenamiento-frio"
    status = "Enabled"
    filter { prefix = "auditoria/" }
    transition {
      days          = 90
      storage_class = "GLACIER_IR"
    }
  }
}

# SQL: PostgreSQL Multi-AZ (réplica síncrona en otra AZ, failover automático) en bloques gp3
resource "aws_db_subnet_group" "datos" {
  name       = "sng-datos"
  subnet_ids = aws_subnet.datos[*].id
}

resource "aws_db_instance" "postgres" {
  identifier                  = "banco-andino-pg"
  engine                      = "postgres"
  engine_version              = "16"
  instance_class              = var.clase_rds
  allocated_storage           = 100
  max_allocated_storage       = 500
  storage_type                = "gp3"
  storage_encrypted           = true
  multi_az                    = true
  db_name                     = "banco"
  username                    = "banco"
  manage_master_user_password = true   # la clave la guarda AWS Secrets Manager
  db_subnet_group_name        = aws_db_subnet_group.datos.name
  vpc_security_group_ids      = [aws_security_group.datos.id]
  backup_retention_period     = 14
  deletion_protection         = var.entorno == "produccion"
  skip_final_snapshot         = var.entorno != "produccion"
  performance_insights_enabled = true
}

# NoSQL clave-valor: Redis con réplica y failover automático
resource "aws_elasticache_subnet_group" "datos" {
  name       = "sng-cache"
  subnet_ids = aws_subnet.datos[*].id
}

resource "aws_elasticache_replication_group" "redis" {
  replication_group_id       = "banco-andino-redis"
  description                = "Cache de saldos"
  engine                     = "redis"
  node_type                  = "cache.t4g.small"
  num_cache_clusters         = 2
  automatic_failover_enabled = true
  multi_az_enabled           = true
  subnet_group_name          = aws_elasticache_subnet_group.datos.name
  security_group_ids         = [aws_security_group.datos.id]
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
}
