# Open this one in your browser (same origin as the API, so no CORS needed locally)
output "website_url" {
  value = "http://localhost:4566/${aws_s3_bucket.site.id}/index.html"
}

# The SES inbox: every notification email the Schedules Lambda sends shows up here
output "inbox_url" {
  value = "http://localhost:4566/${aws_s3_bucket.site.id}/inbox.html"
}

# The same page through S3 website hosting, as it would be on AWS
output "website_endpoint_url" {
  value = "http://${aws_s3_bucket.site.id}.s3-website.localhost.localstack.cloud:4566/"
}

# Base URL of the API stage. Routes: /login, /employees, /schedules, /me/schedule, /me/notifications
output "api_base_url" {
  value = local.api_base_url
}
