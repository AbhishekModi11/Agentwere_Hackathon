# Sandbox error rate

`error_rate{version="..."}` is the fraction of failed `/work` requests
completed in the last 60 seconds during the current activation. An atomic
replacement of `current_version` marks a new activation, even when the same
version is selected again. The service observes that change within its
one-second cache and publishes the new rate once it has at least 20 eligible
requests. A rollback therefore shows recovery from actual v1 requests without
waiting for v2 failures to age out. At the default 10 requests per second,
the new rate typically appears in about two seconds after activation is observed.
Per-version counters and latency histograms accumulate across activations
until the service process restarts.
