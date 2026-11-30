locals {
    bucket_names = {
        "dfc-anyway" = {}
        "dfc-anyway-full-db-dumps" = {}
        "dfc-anyway.co.il" = {}
        "dfc-anyway-cbs" = {}
        "dfc-anyway-partial-db-dumps" = {}
        "dfc2-anyway-full-db-dumps" = {}
        "dfc2-anyway-partial-db-dumps" = {}
    }
}

resource "aws_s3_bucket" "bucket" {
    for_each = local.bucket_names
    bucket = each.key
}

locals {
    # DB dump buckets: dumps older than this are deleted automatically
    db_dumps_buckets = [
        "dfc-anyway-full-db-dumps",
        "dfc-anyway-partial-db-dumps",
        "dfc2-anyway-full-db-dumps",
        "dfc2-anyway-partial-db-dumps",
    ]
    db_dumps_retention_days = 365
}

resource "aws_s3_bucket_lifecycle_configuration" "db_dumps" {
    for_each = toset(local.db_dumps_buckets)
    bucket = aws_s3_bucket.bucket[each.key].id

    rule {
        id = "expire-old-db-dumps"
        status = "Enabled"
        filter {}
        expiration {
            days = local.db_dumps_retention_days
        }
        # in case versioning is enabled on the bucket, also remove old versions
        noncurrent_version_expiration {
            noncurrent_days = 1
        }
        abort_incomplete_multipart_upload {
            days_after_initiation = 7
        }
    }

    # in case versioning is enabled: remove delete markers left behind once all their versions are gone
    # (can't be combined with expiration.days in the same rule)
    rule {
        id = "remove-expired-delete-markers"
        status = "Enabled"
        filter {}
        expiration {
            expired_object_delete_marker = true
        }
    }
}
