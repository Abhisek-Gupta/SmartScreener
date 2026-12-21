"""What the job commands share: --wait, and errors that end a job shown as a command error."""

from contextlib import nullcontext

from django.core.management.base import BaseCommand, CommandError

from webapp.analysis.jobs import Cancelled, JobRunning, waiting
from webapp.analysis.tasks import TaskError


class JobCommand(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--wait", action="store_true", help="wait for a running job instead of stopping")

    def tell(self, line: str) -> None:
        self.stdout.write(line)
        self.stdout.flush()                                 # a long job is followed as it goes

    def run_job(self, wait: bool, action):
        try:
            with waiting() if wait else nullcontext():
                return action()
        except (JobRunning, TaskError, Cancelled) as exc:
            raise CommandError(str(exc)) from None
