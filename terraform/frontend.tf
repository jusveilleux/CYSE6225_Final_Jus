# The upload / employee page, hosted as an S3 static website.
# Terraform writes the API URL into the page as it uploads it.

resource "aws_s3_bucket" "site" {
  bucket        = var.site_bucket
  force_destroy = true
}

resource "aws_s3_bucket_website_configuration" "site" {
  bucket = aws_s3_bucket.site.id
  index_document {
    suffix = "index.html"
  }
}

resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = false
  block_public_policy     = false
  ignore_public_acls      = false
  restrict_public_buckets = false
}

resource "aws_s3_bucket_policy" "site" {
  bucket = aws_s3_bucket.site.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = "*"
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.site.arn}/*"
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.site]
}

resource "aws_s3_object" "index" {
  bucket       = aws_s3_bucket.site.id
  key          = "index.html"
  content_type = "text/html"
  content = templatefile("${path.module}/../frontend/index.html.tftpl", {
    api_base_url = local.api_base_url
  })
}

# The SES inbox viewer: shows the emails LocalStack's SES has "sent".
# Served from the same address as LocalStack, so it can read /_aws/ses directly.
resource "aws_s3_object" "inbox" {
  bucket       = aws_s3_bucket.site.id
  key          = "inbox.html"
  content_type = "text/html"
  source       = "${path.module}/../frontend/inbox.html"
  etag         = filemd5("${path.module}/../frontend/inbox.html") # re-upload when the file changes
}
