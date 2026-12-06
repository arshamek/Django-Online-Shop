"""
Gunicorn settings for production (used by deploy/docker-compose.prod.yml: `gunicorn -c config/gunicorn.conf.py config.wsgi`).

Never `runserver` in production. Sync workers are used on purpose: every request is short, CPU/DB bound and the
slow work (providers, imports, translations) runs in Celery. WEB_CONCURRENCY = workers (rule of thumb: 2 x cores + 1,
but never more than the SQL Server connection budget allows: workers x CONN_MAX_AGE-held connections).
"""

import multiprocessing
import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("WEB_CONCURRENCY", min(2 * multiprocessing.cpu_count() + 1, 9)))
worker_class = "sync"
timeout = 30  # a request that needs longer belongs in a Celery task
graceful_timeout = 30
keepalive = 5
# Recycle workers: bounds the impact of any slow memory growth; the jitter avoids all workers restarting together.
max_requests = 2000
max_requests_jitter = 200
worker_tmp_dir = "/dev/shm"  # heartbeat files on tmpfs: a slow disk must not make gunicorn kill healthy workers
# nginx is the only client; Django reads X-Forwarded-Proto itself (SECURE_PROXY_SSL_HEADER) and client IPs through
# TRUSTED_PROXY_COUNT, so gunicorn must not be reachable from anywhere but the proxy (see the compose network layout).
forwarded_allow_ips = os.environ.get("FORWARDED_ALLOW_IPS", "*")
accesslog = None  # structured access logging is done by apps.common.middleware (no query strings, no bodies)
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
limit_request_line = 4094
limit_request_fields = 50
limit_request_field_size = 8190
