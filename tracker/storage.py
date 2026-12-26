"""Private audio storage. Local disk by default, Cloudflare R2 when configured."""
from django.conf import settings
from django.core.files.storage import FileSystemStorage


def get_audio_storage():
    if settings.PRIVATE_AUDIO_BACKEND == "r2":
        from storages.backends.s3 import S3Storage  # requirements-r2.txt

        return S3Storage()
    settings.PRIVATE_AUDIO_ROOT.mkdir(parents=True, exist_ok=True)
    return FileSystemStorage(location=str(settings.PRIVATE_AUDIO_ROOT), base_url=None)
