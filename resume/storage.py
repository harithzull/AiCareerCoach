"""Private exact-key storage (local disk or private S3/Cloudflare R2). No public URLs."""
from io import BytesIO
import re

from django.conf import settings
from django.core.files.storage import FileSystemStorage


_KEY_PATTERN = re.compile(r'[0-9a-f]{32}\.(pdf|docx)')


class ResumeStorageError(Exception):
    def __init__(self):
        super().__init__('Private resume storage is unavailable')


class PrivateResumeStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(location=settings.PRIVATE_RESUME_ROOT, base_url=None,
                         file_permissions_mode=0o600, directory_permissions_mode=0o700)

    def get_available_name(self, name, max_length=None):
        if not _KEY_PATTERN.fullmatch(name) or self.exists(name):
            raise ResumeStorageError()
        return name

    def url(self, name):
        raise NotImplementedError('Resume files have no public URL')


class PrivateS3ResumeStorage:
    """Exact-key private S3 / Cloudflare R2 backend using boto3 (never public URLs)."""

    def __init__(self):
        import boto3
        from botocore.config import Config

        bucket = getattr(settings, 'RESUME_S3_BUCKET', '').strip()
        if not bucket:
            raise ResumeStorageError()
        self.bucket = bucket
        prefix = getattr(settings, 'RESUME_S3_PREFIX', 'resumes/').strip('/')
        self.prefix = f'{prefix}/' if prefix else ''
        kwargs = {
            'region_name': getattr(settings, 'RESUME_S3_REGION', 'auto') or 'auto',
            'config': Config(signature_version='s3v4', connect_timeout=10, read_timeout=20),
        }
        endpoint = getattr(settings, 'RESUME_S3_ENDPOINT_URL', '').strip()
        if endpoint:
            kwargs['endpoint_url'] = endpoint
        ak = getattr(settings, 'RESUME_S3_ACCESS_KEY_ID', '').strip()
        sk = getattr(settings, 'RESUME_S3_SECRET_ACCESS_KEY', '').strip()
        if ak and sk:
            kwargs['aws_access_key_id'] = ak
            kwargs['aws_secret_access_key'] = sk
        self.client = boto3.client('s3', **kwargs)

    def _object_key(self, name):
        if not _KEY_PATTERN.fullmatch(name):
            raise ResumeStorageError()
        return f'{self.prefix}{name}'

    def exists(self, name):
        from botocore.exceptions import ClientError
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._object_key(name))
            return True
        except ClientError:
            return False

    def save(self, name, content):
        key = self._object_key(name)
        data = content.read()
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType='application/octet-stream',
            ServerSideEncryption='AES256',
        )
        return name

    def open(self, name, mode='rb'):
        obj = self.client.get_object(Bucket=self.bucket, Key=self._object_key(name))
        return BytesIO(obj['Body'].read())

    def delete(self, name):
        self.client.delete_object(Bucket=self.bucket, Key=self._object_key(name))

    def url(self, name):
        raise NotImplementedError('Resume files have no public URL')


def private_storage():
    # Resolve on each call so test storage and private cloud backends can switch
    # cleanly via settings without putting paths on model fields or migrations.
    if getattr(settings, 'RESUME_STORAGE_BACKEND', 'local') == 's3':
        return PrivateS3ResumeStorage()
    return PrivateResumeStorage()


def remove_file(document):
    try:
        private_storage().delete(document.storage_key)
    except Exception:
        raise ResumeStorageError() from None
