variable "db_user" {
  type    = string
  default = "app"
}

variable "db_password" {
  type      = string
  sensitive = true
}

variable "db_name" {
  type    = string
  default = "records"
}

variable "db_host" {
  type    = string
  default = "postgres"
}

variable "stage_name" {
  type    = string
  default = "dev"
}

variable "sender_email" {
  type    = string
  default = "scheduler@example.com"
}

# ---- sign-in ----

variable "admin_password" {
  type      = string
  sensitive = true
}

variable "employee_password" {
  type      = string
  sensitive = true
}

# Each ID becomes a login. Keep this in step with the roster sheet.
variable "employee_ids" {
  type    = list(string)
  default = ["emp1", "emp2", "emp3", "emp4", "emp5"]
}

variable "token_minutes" {
  type    = number
  default = 60
}

# ---- website ----

variable "site_bucket" {
  type    = string
  default = "shift-notifier-site"
}
