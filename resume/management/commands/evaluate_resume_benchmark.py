"""Dispatch benchmark work to an offline process with its own SQLite database."""
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from resume.benchmark.dataset import FORMATS, PARTITIONS


class Command(BaseCommand):
    help = 'Validate or run the isolated, offline resume-benchmark-v1 evaluation.'
    requires_system_checks = []

    def add_arguments(self, parser):
        partition = parser.add_mutually_exclusive_group()
        partition.add_argument('--partition', choices=tuple(PARTITIONS))
        partition.add_argument('--all', action='store_true')
        parser.add_argument('--case-id', action='append')
        parser.add_argument('--format', dest='formats', nargs='+', choices=FORMATS)
        parser.add_argument('--output-dir', type=Path)
        parser.add_argument('--verbose-diagnostics', action='store_true')
        parser.add_argument('--validate-only', action='store_true')
        parser.add_argument('--legacy-only', action='store_true')
        parser.add_argument('--suite', choices=('original', 'realistic', 'reserved'), default='original')
        parser.add_argument('--reserved-data-dir', type=Path)
        parser.add_argument('--frozen-commit')

    def handle(self, *args, **options):
        command = [sys.executable, '-B', '-m', 'resume.benchmark.worker']
        for name, flag in (('all', '--all'), ('validate_only', '--validate-only'),
                           ('verbose_diagnostics', '--verbose-diagnostics'), ('legacy_only', '--legacy-only')):
            if options[name]:
                command.append(flag)
        for name, flag in (('partition', '--partition'), ('output_dir', '--output-dir'), ('suite', '--suite'),
                           ('reserved_data_dir', '--reserved-data-dir'), ('frozen_commit', '--frozen-commit')):
            if options[name] is not None:
                value = options[name].resolve() if name in ('output_dir', 'reserved_data_dir') else options[name]
                command.extend([flag, str(value)])
        for case_id in options['case_id'] or []:
            command.extend(['--case-id', case_id])
        if options['formats']:
            command.extend(['--format', *options['formats']])
        environment = {name: os.environ[name] for name in ('SYSTEMROOT', 'WINDIR', 'PATH', 'TEMP', 'TMP', 'LANG', 'LC_ALL')
                       if name in os.environ}
        environment['PYTHONIOENCODING'] = 'utf-8'
        result = subprocess.run(command, env=environment, cwd=settings.BASE_DIR, capture_output=True,
                                text=True, encoding='utf-8', check=False)
        if result.returncode:
            raise CommandError(result.stderr.strip() or 'Benchmark worker failed.')
        self.stdout.write(result.stdout.strip())
