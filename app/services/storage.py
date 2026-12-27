"""Tenant-partitioned secure prescription file storage (local private dir or AWS S3)."""

from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import re
import uuid

from fastapi import HTTPException, UploadFile, status

from app.config import Settings

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}


@dataclass
class StoredPrescription:
    storage_backend: str
    storage_path: str
    original_filename: str
    content_type: str
    sha256: str
    size_bytes: int


def _sanitize_filename(filename: str | None) -> str:
    base = Path(filename or "prescription").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:200] or "prescription"


def _detect_magic_type(data: bytes) -> str | None:
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class PrescriptionStorageService:
    """Validates and stores prescriptions partitioned strictly per store_slug."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if self.settings.storage_backend == "local":
            self.settings.prescription_storage_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(
        self, store_slug: str, order_id: str, upload: UploadFile
    ) -> StoredPrescription:
        original_name = _sanitize_filename(upload.filename)
        ext = Path(original_name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported prescription format. Allowed: JPG, JPEG, PNG, WEBP, PDF.",
            )

        data = await upload.read(self.settings.max_prescription_bytes + 1)
        if not data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded prescription file is empty.",
            )
        if len(data) > self.settings.max_prescription_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Prescription file exceeds {self.settings.max_prescription_size_mb} MB limit.",
            )

        detected_type = _detect_magic_type(data)
        expected_type = ALLOWED_EXTENSIONS[ext]
        if detected_type is None or detected_type != expected_type:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Prescription file content does not match a valid image or PDF.",
            )

        digest = hashlib.sha256(data).hexdigest()
        object_name = f"{order_id}_{uuid.uuid4().hex}{ext}"

        if self.settings.storage_backend == "s3":
            storage_path = self._save_to_s3(store_slug, object_name, data, detected_type)
        else:
            storage_path = self._save_to_local(store_slug, object_name, data)

        logger.info(
            "Stored prescription securely in tenant partition",
            extra={
                "extra_data": {
                    "store_slug": store_slug,
                    "order_id": order_id,
                    "backend": self.settings.storage_backend,
                    "size_bytes": len(data),
                    "sha256": digest,
                }
            },
        )
        return StoredPrescription(
            storage_backend=self.settings.storage_backend,
            storage_path=storage_path,
            original_filename=original_name,
            content_type=detected_type,
            sha256=digest,
            size_bytes=len(data),
        )

    def _save_to_local(self, store_slug: str, object_name: str, data: bytes) -> str:
        root = self.settings.prescription_storage_dir.resolve()
        tenant_dir = (root / store_slug).resolve()
        if tenant_dir.parent != root:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid store storage partition.",
            )
        tenant_dir.mkdir(parents=True, exist_ok=True)
        target = (tenant_dir / object_name).resolve()
        if target.parent != tenant_dir:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid prescription storage path.",
            )
        target.write_bytes(data)
        return f"{store_slug}/{object_name}"

    def _save_to_s3(
        self, store_slug: str, object_name: str, data: bytes, content_type: str
    ) -> str:
        import boto3

        if not self.settings.s3_bucket_name:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="S3_BUCKET_NAME must be configured when STORAGE_BACKEND=s3.",
            )
        prefix = self.settings.s3_prescription_prefix.strip("/")
        key = f"{prefix}/{store_slug}/{object_name}" if prefix else f"{store_slug}/{object_name}"
        client = boto3.client("s3", region_name=self.settings.aws_region)
        client.put_object(
            Bucket=self.settings.s3_bucket_name,
            Key=key,
            Body=data,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )
        return key

    def read_prescription(self, store_slug: str, backend: str, storage_path: str) -> bytes:
        if backend == "local":
            root = self.settings.prescription_storage_dir.resolve()
            tenant_dir = (root / store_slug).resolve()
            target = (root / storage_path).resolve()
            # Strictly enforce that the resolved file belongs inside THIS tenant's folder
            if target.parent != tenant_dir or not target.is_file():
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Prescription file not found in store storage.",
                )
            return target.read_bytes()

        if backend == "s3":
            import boto3

            prefix = self.settings.s3_prescription_prefix.strip("/")
            expected_prefix = f"{prefix}/{store_slug}/" if prefix else f"{store_slug}/"
            if not storage_path.startswith(expected_prefix):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Prescription key does not belong to this store partition.",
                )
            client = boto3.client("s3", region_name=self.settings.aws_region)
            resp = client.get_object(Bucket=self.settings.s3_bucket_name, Key=storage_path)
            return resp["Body"].read()

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Prescription is hosted externally ({storage_path}); fetch it from the store's EC2 storage.",
        )
