from botocore.exceptions import ClientError

from app.core.config import settings


class MissingObject(Exception):
    pass


def configured() -> bool:
    return bool(
        settings.do_spaces_access_key_id
        and settings.do_spaces_secret_access_key
        and settings.do_spaces_bucket
        and settings.do_spaces_endpoint
    )


def object_key(channel: str, file_id: str) -> str:
    prefix = settings.do_spaces_prefix.strip("/")
    name = f"{channel}/{file_id}"
    return f"{prefix}/{name}" if prefix else name


def _client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        region_name=settings.do_spaces_region or "blr1",
        endpoint_url=settings.do_spaces_endpoint,
        aws_access_key_id=settings.do_spaces_access_key_id,
        aws_secret_access_key=settings.do_spaces_secret_access_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def put_bytes(channel: str, file_id: str, content: bytes, content_type: str) -> None:
    _client().put_object(
        Bucket=settings.do_spaces_bucket,
        Key=object_key(channel, file_id),
        Body=content,
        ContentType=content_type,
        ContentLength=len(content),
    )


def get_bytes(channel: str, file_id: str) -> bytes:
    try:
        stored = _client().get_object(Bucket=settings.do_spaces_bucket, Key=object_key(channel, file_id))
    except ClientError as error:
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in {"NoSuchKey", "404", "NotFound"}:
            raise MissingObject from error
        raise
    return stored["Body"].read()
