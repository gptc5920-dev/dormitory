from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from monitoring.model_assets import MODEL_ASSETS


def checkpoint_digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


class Command(BaseCommand):
    help = "Install and verify pinned bottle, pose, and smoke/fire checkpoints."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="Verify installed files without downloading.")

    def handle(self, *args, **options):
        directory = Path(settings.BASE_DIR) / "models"
        directory.mkdir(parents=True, exist_ok=True)
        for asset in MODEL_ASSETS:
            target = directory / asset["name"]
            if target.exists():
                if checkpoint_digest(target) != asset["sha256"]:
                    raise CommandError(f"{target.name} differs from the pinned model; the existing file was left unchanged.")
                self.stdout.write(f"Verified {target.name}")
                continue
            if options["check"]:
                raise CommandError(f"Missing {target.name}. Run install_detection_models without --check.")
            temporary = None
            try:
                self.stdout.write(f"Downloading {target.name}")
                with NamedTemporaryFile(dir=directory, suffix=".download", delete=False) as stream:
                    temporary = Path(stream.name)
                    with urlopen(asset["url"], timeout=60) as response:
                        while chunk := response.read(1024 * 1024):
                            stream.write(chunk)
                if checkpoint_digest(temporary) != asset["sha256"]:
                    raise CommandError(f"Checksum mismatch for {target.name}; the download was rejected.")
                temporary.replace(target)
                self.stdout.write(self.style.SUCCESS(f"Installed {target.name}"))
            except OSError as exc:
                raise CommandError(f"Cannot install {target.name}: {exc}") from exc
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
