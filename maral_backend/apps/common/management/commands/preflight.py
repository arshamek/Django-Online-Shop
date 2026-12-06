"""`python manage.py preflight [--strict] [--json]` - go-live configuration gate (see apps/common/preflight.py)."""

import json

from django.core.management.base import BaseCommand

from apps.common import preflight


class Command(BaseCommand):
    help = "Check production configuration that Django's own deploy check cannot judge. Exit 1 on any ERROR."

    def add_arguments(self, parser):
        parser.add_argument("--strict", action="store_true", help="Treat WARNING findings as failures too.")
        parser.add_argument("--json", action="store_true", help="Machine-readable output.")

    def handle(self, *args, **opts):
        findings = preflight.run_preflight()
        code = preflight.exit_code(findings, strict=opts["strict"])
        if opts["json"]:
            self.stdout.write(
                json.dumps(
                    {
                        "ok": code == 0,
                        "findings": [{"severity": f.severity, "code": f.code, "message": f.message} for f in findings],
                    },
                    ensure_ascii=False,
                )
            )
        else:
            for finding in findings:
                self.stdout.write(str(finding))
            errors = sum(f.severity == preflight.ERROR for f in findings)
            warnings = len(findings) - errors
            self.stdout.write(f"preflight: {errors} error(s), {warnings} warning(s) -> {'FAIL' if code else 'PASS'}")
        raise SystemExit(code)
