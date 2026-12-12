variable "region" {
  description = "Región AWS. us-east-1 por costo; sa-east-1 (São Paulo) si se prioriza latencia a Lima."
  type        = string
  default     = "us-east-1"
}

variable "entorno" {
  type    = string
  default = "demo"
}

variable "clase_rds" {
  type    = string
  default = "db.m6g.large"
}
