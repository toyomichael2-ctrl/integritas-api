"""Storage for uploaded documents (project files): Cloudinary's raw store when Cloudinary is configured,
so PDFs, Word files and text upload as documents rather than being rejected as images."""
from django.conf import settings


def project_file_storage():
    from django.core.files.storage import default_storage
    if 'MediaCloudinaryStorage' not in str(getattr(settings, 'DEFAULT_FILE_STORAGE', '')):
        return default_storage
    from cloudinary_storage.storage import RawMediaCloudinaryStorage
    return RawMediaCloudinaryStorage()
