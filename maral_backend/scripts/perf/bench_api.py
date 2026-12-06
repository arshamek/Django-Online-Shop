#!/usr/bin/env python
"""
In-process API benchmark: wall time (p50/p95/max) and SQL query count per endpoint, cold and warm cache.
Produces the BEFORE / AFTER evidence the performance work must be judged on - run it twice and compare.

    # 1. a DISPOSABLE database (the seed step writes thousands of rows):
    DB_NAME=maral_bench python manage.py migrate
    DB_NAME=maral_bench python scripts/perf/bench_api.py --seed-products 5000 --yes-this-database-is-disposable
    # 2. before the change:
    DB_NAME=maral_bench python scripts/perf/bench_api.py --out before.json
    # 3. after the change:
    DB_NAME=maral_bench python scripts/perf/bench_api.py --out after.json
    python scripts/perf/bench_api.py --compare before.json after.json      # exit 1 on a regression

Measures the Django stack (middleware, views, ORM, serialisation, cache) on the machine it runs on. It does NOT include
nginx, TLS, network latency or concurrent load: use a load tool (k6 / locust) against staging for throughput and
capacity numbers. Numbers are only comparable between runs on the same machine, database and data volume.
Status: written in Phase 12, NOT executed in the authoring environment (no database available there).
"""

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

REGRESSION_PCT = 20.0  # a p95 slower by more than this, or ANY extra query, fails --compare


def endpoints(slug: str) -> dict[str, str]:
    return {
        "homepage": "/api/v1/storefront/homepage",
        "listing": "/api/v1/products?page_size=24",
        "listing+filters": "/api/v1/products?page_size=24&available=true&sort=-popularity",
        "search": "/api/v1/products/search?q=coat",
        "filters": "/api/v1/products/filters",
        "detail": f"/api/v1/products/{slug}",
    }


def run(iterations: int, out: str | None) -> None:
    import django

    django.setup()
    from django.db import connection
    from django.test import Client
    from django.test.utils import CaptureQueriesContext

    from apps.catalog import cache as catalog_cache
    from apps.catalog.models import Product

    first = Product.objects.order_by("id").first()
    if first is None:
        sys.exit("no products: load demo data or use --seed-products")
    client = Client(HTTP_HOST="localhost")
    result = {"products": Product.objects.count(), "iterations": iterations, "endpoints": {}}
    for name, path in endpoints(first.slug).items():
        row = {}
        for mode in ("cold", "warm"):
            times, queries = [], []
            for _ in range(iterations):
                if mode == "cold":
                    catalog_cache.bump_version()  # force a rebuild: this is the cost a cache miss pays
                with CaptureQueriesContext(connection) as ctx:
                    started = time.perf_counter()
                    response = client.get(path, HTTP_ACCEPT_LANGUAGE="fa")
                    times.append((time.perf_counter() - started) * 1000)
                assert response.status_code in (200, 304), (path, response.status_code)
                queries.append(len(ctx))
            times.sort()
            row[mode] = {
                "p50_ms": round(statistics.median(times), 2),
                "p95_ms": round(times[max(int(len(times) * 0.95) - 1, 0)], 2),
                "max_ms": round(times[-1], 2),
                "queries": max(queries),
            }
        result["endpoints"][name] = row
        print(f"{name:16} cold p50={row['cold']['p50_ms']:>8}ms q={row['cold']['queries']:<3}  warm p50={row['warm']['p50_ms']:>8}ms q={row['warm']['queries']}")
    if out:
        Path(out).write_text(json.dumps(result, indent=2))
        print("written", out)


def seed(count: int) -> None:
    import django

    django.setup()
    from django.conf import settings

    from tests import catalog_factories as f

    name = settings.DATABASES["default"]["NAME"]
    print(f"seeding {count} products into database {name!r} (slow: every product refreshes its search projection)")
    sizes, colors = ["xs", "s", "m", "l", "xl"], ["black", "red", "blue", "white"]
    for i in range(count):
        f.product(
            f"bench-{i}",
            names={"fa": f"کت پشمی مدل {i}", "en": f"Wool coat model {i}"},
            variants=[{"size": sizes[(i + j) % 5], "color": colors[(i + j) % 4], "final": 500_000 + (i % 97) * 10_000} for j in range(4)],
        )


def compare(before: str, after: str) -> int:
    a, b = json.loads(Path(before).read_text()), json.loads(Path(after).read_text())
    worst = 0
    print(f"{'endpoint':16} {'mode':5} {'p95 before':>11} {'p95 after':>10} {'delta':>8}  queries")
    for name in a["endpoints"]:
        for mode in ("cold", "warm"):
            x, y = a["endpoints"][name][mode], b["endpoints"].get(name, {}).get(mode)
            if y is None:
                continue
            delta = (y["p95_ms"] - x["p95_ms"]) / x["p95_ms"] * 100 if x["p95_ms"] else 0.0
            bad = delta > REGRESSION_PCT or y["queries"] > x["queries"]
            worst |= bad
            print(f"{name:16} {mode:5} {x['p95_ms']:>10}ms {y['p95_ms']:>9}ms {delta:>+7.1f}%  {x['queries']} -> {y['queries']}{'   <-- REGRESSION' if bad else ''}")
    if a["products"] != b["products"]:
        print(f"WARNING: data volume differs ({a['products']} vs {b['products']} products): comparison is not valid")
    return 1 if worst else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iterations", type=int, default=30)
    ap.add_argument("--out")
    ap.add_argument("--seed-products", type=int, metavar="N")
    ap.add_argument("--yes-this-database-is-disposable", action="store_true")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    args = ap.parse_args()
    if args.compare:
        sys.exit(compare(*args.compare))
    if args.seed_products:
        if not args.yes_this_database_is_disposable:
            sys.exit("refusing to seed: pass --yes-this-database-is-disposable (use a scratch database such as maral_bench)")
        seed(args.seed_products)
    else:
        run(args.iterations, args.out)
