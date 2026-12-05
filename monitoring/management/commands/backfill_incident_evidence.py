from PIL import Image
from io import BytesIO

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Exists, OuterRef

from monitoring.models import Incident, IncidentEvidence


class Command(BaseCommand):
    help = "Copy available legacy incident snapshots into database evidence; leave missing originals unchanged."

    def handle(self, *args, **options):
        copied = missing = 0
        incidents = Incident.objects.annotate(saved=Exists(IncidentEvidence.objects.filter(incident_id=OuterRef('pk')))).filter(saved=False).exclude(snapshot='')
        for incident in incidents.iterator(chunk_size=100):
            try:
                with incident.snapshot.open('rb') as source:
                    data = source.read(settings.MAX_IMAGE_UPLOAD_BYTES + 1)
                if len(data) > settings.MAX_IMAGE_UPLOAD_BYTES:
                    raise ValueError('Oversized image')
                with Image.open(BytesIO(data)) as image:
                    content_type = Image.MIME.get(image.format)
                    image.verify()
                if not content_type or not content_type.startswith('image/'):
                    raise ValueError('Invalid image')
            except (OSError, ValueError, Image.DecompressionBombError):
                missing += 1
                continue
            _, created = IncidentEvidence.objects.get_or_create(incident=incident, defaults={'image': data, 'content_type': content_type})
            copied += int(created)
        self.stdout.write(f'Copied {copied} snapshots. {missing} originals were missing or unreadable.')
