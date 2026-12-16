


"""Firebase Firestore + Supabase Storage persistence for Jaguar AI."""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import uuid

from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

import firebase_admin
from firebase_admin import auth as firebase_auth, credentials, firestore

from flask import current_app
try:
    from supabase import create_client
except Exception:
    create_client = None
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


# ==========================================================
# ERRORS
# ==========================================================

class DBError(Exception):
    """Raised when a Firebase persistence operation fails."""


class StorageError(Exception):
    """Raised when a Supabase Storage operation fails."""


class OTPResendRateLimitError(DBError):
    """Raised when an account requests verification codes too frequently."""


# ==========================================================
# CLIENTS
# ==========================================================

_firestore_client = None
_supabase_client = None


def _credential():
    credentials_json = (
        os.getenv("FIREBASE_CREDENTIALS_JSON")
        or os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON")
    )

    credentials_path = (
        os.getenv("FIREBASE_CREDENTIALS_PATH")
        or os.getenv("FIREBASE_SERVICE_ACCOUNT_FILE")
    )

    if credentials_json:
        try:
            return credentials.Certificate(json.loads(credentials_json))
        except (json.JSONDecodeError, ValueError) as exc:
            raise DBError(
                "Firebase credentials JSON is invalid."
            ) from exc

    if credentials_path:
        if not os.path.isfile(credentials_path):
            raise DBError(
                "Firebase credentials file was not found."
            )

        return credentials.Certificate(credentials_path)

    raise DBError("Firebase credentials are missing.")


def _client():
    """Initialize and return Firestore client."""

    global _firestore_client

    if _firestore_client is not None:
        return _firestore_client

    try:
        firebase_admin.get_app()

    except ValueError:
        options = {}

        project_id = os.getenv("FIREBASE_PROJECT_ID")

        if project_id:
            options["projectId"] = project_id

        firebase_admin.initialize_app(
            _credential(),
            options
        )

    _firestore_client = firestore.client()

    return _firestore_client


def _storage():
    """Initialize and return Supabase client."""

    global _supabase_client

    if _supabase_client is not None:
        return _supabase_client

    if create_client is None:
        raise StorageError(
            "Supabase package is not installed."
        )

    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_SECRET_KEY")

    if not supabase_url or not supabase_key:
        raise StorageError(
            "Supabase URL or secret key is missing."
        )

    try:
        _supabase_client = create_client(
            supabase_url,
            supabase_key
        )

        return _supabase_client

    except Exception as exc:
        raise StorageError(
            "Could not initialize Supabase."
        ) from exc


def get_supabase_client():
    """Return the server-side Supabase client for structured cloud data."""
    return _storage()


def verify_firebase_id_token(token: str) -> Dict[str, Any]:
    if not token:
        raise DBError("Firebase ID token is required.")
    _client()
    try:
        return firebase_auth.verify_id_token(token, check_revoked=True)
    except Exception as exc:
        raise DBError("Firebase ID token is invalid or expired.") from exc


def _bucket():
    return os.getenv(
        "SUPABASE_BUCKET",
        "jaguar-uploads"
    )


def init_firebase() -> None:
    """Initialize Firebase and verify Firestore."""

    next(
        iter(
            _client().collection("users").limit(1).stream()
        ),
        None
    )


def init_db() -> None:
    """Compatibility entry point."""

    init_firebase()


def init_storage() -> None:
    """Verify Supabase configuration."""

    _storage()


# ==========================================================
# GENERAL HELPERS
# ==========================================================

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _user_ref(user_id: str):
    return (
        _client()
        .collection("users")
        .document(str(user_id))
    )


def _user_from_snapshot(snapshot) -> Optional[Dict[str, Any]]:

    if not snapshot.exists:
        return None

    row = snapshot.to_dict() or {}
    row["id"] = snapshot.id

    return row


def _find_user(
    field: str,
    value: str
) -> Optional[Dict[str, Any]]:

    snapshots = (
        _client()
        .collection("users")
        .where(
            filter=firestore.FieldFilter(
                field, "==", value
            )
        )
        .limit(1)
        .stream()
    )

    snapshot = next(iter(snapshots), None)

    return (
        _user_from_snapshot(snapshot)
        if snapshot else None
    )


# ==========================================================
# USERS / AUTHENTICATION
# ==========================================================

def create_user(
    username: str,
    email: str,
    password: str,
    full_name: str = "",
    role: str = "student"
) -> Dict[str, Any]:

    username = (username or "").strip()
    email = (email or "").strip().lower()

    if not username or not email or not password:
        raise DBError(
            "Username, email, and password are required."
        )

    if len(password) < 6:
        raise DBError(
            "Password must be at least 6 characters."
        )

    # Use a Firestore transaction to prevent TOCTOU duplicate-account
    # races under concurrent registration requests.
    client = _client()

    @firestore.transactional
    def _create_in_transaction(transaction):
        if (
            _find_user("username", username)
            or _find_user("email", email)
        ):
            raise DBError(
                "That username or email is already registered."
            )

        user_id = uuid.uuid4().hex

        row = {
            "id": user_id,
            "username": username,
            "email": email,
            "full_name": (full_name or "").strip(),
            "password_hash": generate_password_hash(password),
            "role": role,
            "created_at": _now(),
            "last_login_at": None,
            "verified": False,
        }

        transaction.set(
            _user_ref(user_id),
            {
                key: value
                for key, value in row.items()
                if key != "id"
            },
        )
        return row

    try:
        return _create_in_transaction(client.transaction())
    except DBError:
        raise
    except Exception as exc:
        raise DBError("User registration failed.") from exc


def verify_login(
    username_or_email: str,
    password: str
) -> Optional[Dict[str, Any]]:

    identifier = (username_or_email or "").strip()

    user = (
        _find_user("username", identifier)
        or _find_user("email", identifier.lower())
    )

    if not user or not check_password_hash(
        user.get("password_hash", ""),
        password or ""
    ):
        return None

    last_login_at = _now()

    _user_ref(user["id"]).update({
        "last_login_at": last_login_at
    })

    user["last_login_at"] = last_login_at

    return user


def get_user_by_id(user_id: str):
    return _user_from_snapshot(
        _user_ref(str(user_id)).get()
    )


def get_user_by_username(username: str):
    return _find_user("username", username)


def get_user_by_email(email: str):
    return _find_user("email", (email or "").strip().lower())


# ==========================================================
# OTP VERIFICATION
# ==========================================================

def save_otp(
    user_id: str,
    otp_code: str,
    expiry_minutes: int = 10,
):
    if not user_id:
        raise DBError("An account is required to save a verification code.")

    now = _now()
    user_ref = _user_ref(user_id)
    transaction = _client().transaction()

    @firestore.transactional
    def save(transaction):
        snapshot = user_ref.get(transaction=transaction)
        if not snapshot.exists:
            raise DBError("Account not found.")
        user = snapshot.to_dict() or {}
        if user.get("verified"):
            raise DBError("This account is already verified.")

        sent_at = [
            timestamp
            for timestamp in user.get("otp_sent_at", [])
            if isinstance(timestamp, datetime)
            and now - timestamp < timedelta(hours=1)
        ]
        latest_send = max(sent_at, default=None)
        if latest_send and (now - latest_send).total_seconds() < 60:
            raise OTPResendRateLimitError(
                "Please wait one minute before requesting another verification code."
            )
        if len(sent_at) >= 5:
            raise OTPResendRateLimitError(
                "Too many verification codes were requested. Try again in an hour."
            )

        sent_at.append(now)
        transaction.set(user_ref, {
            "otp_code": str(otp_code),
            "otp_expires_at": now + timedelta(minutes=expiry_minutes),
            "otp_attempts": 0,
            "otp_sent_at": sent_at[-5:],
        }, merge=True)

    save(transaction)


def verify_otp(user_id: str, otp_code: str) -> bool:
    if not user_id:
        return False

    user_ref = _user_ref(user_id)
    transaction = _client().transaction()
    now = _now()

    @firestore.transactional
    def verify(transaction):
        snapshot = user_ref.get(transaction=transaction)
        if not snapshot.exists:
            return False

        user = snapshot.to_dict() or {}
        stored_otp = user.get("otp_code")
        expiry = user.get("otp_expires_at")
        attempts = int(user.get("otp_attempts", 0) or 0)
        if not stored_otp or not expiry:
            return False
        if expiry <= now:
            transaction.update(user_ref, {
                "otp_code": None,
                "otp_expires_at": None,
                "otp_attempts": 0,
            })
            return False
        if attempts >= 5:
            return False
        if not secrets.compare_digest(str(stored_otp), str(otp_code)):
            attempts += 1
            updates = {"otp_attempts": attempts}
            if attempts >= 5:
                updates.update({
                    "otp_code": None,
                    "otp_expires_at": None,
                })
            transaction.update(user_ref, updates)
            return False

        transaction.update(user_ref, {
            "verified": True,
            "otp_code": None,
            "otp_expires_at": None,
            "otp_attempts": 0,
        })
        return True

    return bool(verify(transaction))


# ==========================================================
# CHAT HISTORY
# ==========================================================

def save_chat_message(
    user_id: str,
    user_message: str,
    assistant_reply: str,
    role_label: str = "",
    source: str = "typed"
) -> None:

    if not user_id:
        return

    _client().collection("chat_history").document(
        uuid.uuid4().hex
    ).set({
        "user_id": str(user_id),
        "role_label": role_label,
        "user_message": user_message,
        "assistant_reply": assistant_reply,
        "source": source,
        "created_at": _now(),
    })


def get_recent_chat(
    user_id: str,
    limit: int = 50
) -> List[Dict[str, Any]]:

    if not user_id:
        return []

    snapshots = (
        _client()
        .collection("chat_history")
        .where(
            filter=firestore.FieldFilter(
                "user_id", "==", str(user_id)
            )
        )
        .order_by(
            "created_at",
            direction=firestore.Query.DESCENDING
        )
        .limit(limit)
        .stream()
    )

    rows = [
        snapshot.to_dict()
        for snapshot in snapshots
    ]

    return list(reversed(rows))


def clear_chat_history(user_id: str) -> None:

    if not user_id:
        return

    collection = _client().collection("chat_history")

    snapshots = collection.where(
        filter=firestore.FieldFilter(
            "user_id", "==", str(user_id)
        )
    ).stream()

    # Firestore batches support at most 500 writes.
    batch = _client().batch()
    count = 0

    for snapshot in snapshots:
        batch.delete(snapshot.reference)
        count += 1

        if count == 450:
            batch.commit()
            batch = _client().batch()
            count = 0

    if count:
        batch.commit()


# ==========================================================
# REMINDERS
# ==========================================================

def save_reminder(
    user_id: str,
    message: str,
    fire_at: datetime,
) -> Dict[str, Any]:
    if not user_id:
        raise DBError("An authenticated user is required to save a reminder.")
    if fire_at.tzinfo is None:
        fire_at = fire_at.replace(tzinfo=timezone.utc)
    fire_at = fire_at.astimezone(timezone.utc)
    reminder_id = uuid.uuid4().hex
    row = {
        "id": reminder_id,
        "user_id": str(user_id),
        "message": message,
        "fire_at": fire_at,
        "fire_at_iso": fire_at.isoformat(),
        "created_at": _now(),
        "status": "pending",
    }
    _client().collection("reminders").document(reminder_id).set(row)
    return {**row, "fire_at_iso": fire_at.isoformat()}


def list_reminders(user_id: str, *, pending_only: bool = False) -> List[Dict[str, Any]]:
    if not user_id:
        raise DBError("An authenticated user is required to list reminders.")
    query = _client().collection("reminders").where(
        filter=firestore.FieldFilter("user_id", "==", str(user_id))
    )
    if pending_only:
        query = query.where(
            filter=firestore.FieldFilter("status", "==", "pending")
        )
    return [
        {"id": snapshot.id, **(snapshot.to_dict() or {})}
        for snapshot in query.stream()
    ]


def mark_reminder_delivered(user_id: str, reminder_id: str) -> bool:
    if not user_id:
        raise DBError("An authenticated user is required to update a reminder.")
    reference = _client().collection("reminders").document(reminder_id)
    snapshot = reference.get()
    row = snapshot.to_dict() if snapshot.exists else None
    if not row or row.get("user_id") != str(user_id):
        return False
    reference.update({"status": "delivered", "delivered_at": _now()})
    return True


def get_reminder(user_id: str, reminder_id: str) -> Optional[Dict[str, Any]]:
    if not user_id:
        raise DBError("An authenticated user is required to read a reminder.")
    snapshot = _client().collection("reminders").document(reminder_id).get()
    row = snapshot.to_dict() if snapshot.exists else None
    if not row or row.get("user_id") != str(user_id):
        return None
    return {"id": snapshot.id, **row}


# ==========================================================
# SUPABASE FILE STORAGE
# ==========================================================

DOCUMENT_EXTENSIONS = {
    ".pdf",
    ".txt",
    ".csv",
    ".docx",
    ".xlsx",
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp"
}

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp"
}

MAX_DOCUMENT_SIZE = 10 * 1024 * 1024
MAX_PROFILE_SIZE = 5 * 1024 * 1024


def _read_upload(
    upload,
    filename: str,
    max_size: int
) -> Tuple[bytes, str, str]:

    """
    Accepts an in-memory upload stream.

    Returns file bytes, safe filename and MIME type.
    """

    if hasattr(upload, "stream") or hasattr(upload, "read"):

        filename = (
            getattr(upload, "filename", None)
            or getattr(upload, "name", None)
            or filename
        )

        stream = getattr(upload, "stream", upload)
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(0)

        content = stream.read()

        content_type = (
            getattr(upload, "mimetype", None)
            or mimetypes.guess_type(filename)[0]
            or "application/octet-stream"
        )

    else:
        raise StorageError("Only in-memory upload streams are accepted.")

    if size <= 0 or size > max_size:
        raise StorageError("File size is invalid or exceeds the limit.")

    safe_name = secure_filename(filename or "")

    if not safe_name:
        raise StorageError("Invalid filename.")

    return content, safe_name, content_type


def upload_to_supabase(
    user_id: str,
    upload,
    folder: str = "uploads",
    filename: str = ""
) -> str:

    """Upload a private file to Supabase Storage."""

    if folder not in {"uploads", "profiles"}:
        raise StorageError("Invalid storage folder.")

    if not get_user_by_id(user_id):
        raise StorageError("Account not found.")

    content, safe_name, content_type = _read_upload(
        upload,
        filename,
        MAX_PROFILE_SIZE
        if folder == "profiles"
        else MAX_DOCUMENT_SIZE
    )

    extension = Path(safe_name).suffix.lower()

    allowed = (
        IMAGE_EXTENSIONS
        if folder == "profiles"
        else DOCUMENT_EXTENSIONS
    )

    if extension not in allowed:
        raise StorageError("Unsupported file extension.")

    if folder == "profiles" and not content_type.startswith("image/"):
        raise StorageError("Profile picture must be an image.")

    cloud_path = (
        f"users/{user_id}/{folder}/"
        f"{uuid.uuid4().hex}{extension}"
    )

    try:
        _storage().storage.from_(_bucket()).upload(
            path=cloud_path,
            file=content,
            file_options={
                "content-type": content_type,
                "cache-control": "3600",
                "upsert": "false"
            }
        )

        return cloud_path

    except Exception as exc:
        raise StorageError(
            "Supabase cloud upload failed."
        ) from exc


def get_storage_url(
    cloud_path: str,
    expires_in: int = 3600
) -> str:

    """Generate a temporary URL for a private cloud file."""

    try:
        result = (
            _storage()
            .storage
            .from_(_bucket())
            .create_signed_url(
                cloud_path,
                expires_in
            )
        )

        url = (
            result.get("signedURL")
            or result.get("signedUrl")
        )

        if not url:
            raise StorageError(
                "Could not generate download URL."
            )

        return url

    except StorageError:
        raise

    except Exception as exc:
        raise StorageError(
            "Signed URL generation failed."
        ) from exc


def delete_storage_file(cloud_path: str) -> None:

    """Delete a file from private Supabase Storage."""

    try:
        _storage().storage.from_(_bucket()).remove(
            [cloud_path]
        )

    except Exception as exc:
        raise StorageError(
            "Could not delete cloud file."
        ) from exc


def download_storage_file(cloud_path: str) -> bytes:

    """Download a private cloud file."""

    try:
        return (
            _storage()
            .storage
            .from_(_bucket())
            .download(cloud_path)
        )

    except Exception as exc:
        raise StorageError(
            "Cloud file download failed."
        ) from exc


# ==========================================================
# UPLOADED FILES
# ==========================================================

def save_uploaded_file(
    user_id: str,
    filename: str,
    filepath,
    filetype: str = "",
    extracted_text: str = ""
) -> str:

    """
    Upload actual file to Supabase.
    Save its cloud path and metadata in Firestore.

    filepath must be an in-memory upload stream.
    """

    if not get_user_by_id(user_id):
        raise DBError("Account not found.")

    cloud_path = None

    try:

        cloud_path = upload_to_supabase(
            user_id=user_id,
            upload=filepath,
            folder="uploads",
            filename=filename
        )

        file_id = uuid.uuid4().hex

        _client().collection("uploaded_files").document(
            file_id
        ).set({
            "user_id": str(user_id),
            "filename": secure_filename(filename),
            "filepath": cloud_path,
            "filetype": filetype,
            "storage_provider": "supabase",
            "extracted_text": (extracted_text or "")[:200000],
            "created_at": _now(),
        })

        return file_id

    except Exception as exc:

        if cloud_path:
            try:
                delete_storage_file(cloud_path)
            except StorageError:
                pass

        if isinstance(exc, DBError):
            raise

        raise DBError(
            "Uploaded file could not be saved."
        ) from exc


def get_uploaded_files(
    user_id: str,
    limit: int = 25
) -> List[Dict[str, Any]]:

    snapshots = (
        _client()
        .collection("uploaded_files")
        .where(
            filter=firestore.FieldFilter(
                "user_id", "==", str(user_id)
            )
        )
        .order_by(
            "created_at",
            direction=firestore.Query.DESCENDING
        )
        .limit(limit)
        .stream()
    )

    return [
        {"id": snapshot.id, **snapshot.to_dict()}
        for snapshot in snapshots
    ]


def get_uploaded_file_url(
    user_id: str,
    file_id: str,
    expires_in: int = 3600
) -> str:

    """Generate URL only for a file owned by this user."""

    snapshot = (
        _client()
        .collection("uploaded_files")
        .document(file_id)
        .get()
    )

    if not snapshot.exists:
        raise DBError("File not found.")

    row = snapshot.to_dict() or {}

    if row.get("user_id") != str(user_id):
        raise DBError("Access denied.")

    path = row.get("filepath", "")

    if not path.startswith(f"users/{user_id}/uploads/"):
        raise DBError("Invalid file reference.")

    return get_storage_url(path, expires_in)


# ==========================================================
# USER PROFILE MANAGEMENT
# ==========================================================

def update_user_profile(
    user_id: str,
    full_name: str
) -> None:

    full_name = (full_name or "").strip()

    if not full_name or len(full_name) > 100:
        raise DBError(
            "Full name must contain 1–100 characters."
        )

    if not get_user_by_id(user_id):
        raise DBError("Account not found.")

    _user_ref(user_id).update({
        "full_name": full_name,
        "updated_at": _now()
    })


def update_profile_photo(
    user_id: str,
    photo_upload,
    filename: str = "profile.jpg",
) -> str:
    """
    Upload profile picture to Supabase.
    Save cloud path in Firestore.
    Remove previous Supabase profile picture.
    """

    user_id = str(user_id)

    user = get_user_by_id(user_id)

    if not user:
        raise DBError("Account not found.")

    old_photo = user.get("profile_photo")
    cloud_path = None

    try:
        upload_name = (
            getattr(photo_upload, "filename", None)
            or getattr(photo_upload, "name", None)
            or filename
        )
        cloud_path = upload_to_supabase(
            user_id=user_id,
            upload=photo_upload,
            folder="profiles",
            filename=Path(upload_name).name,
        )

        # Save Supabase path in Firestore.
        _user_ref(user_id).update({
            "profile_photo": cloud_path,
            "updated_at": _now()
        })

    except Exception as exc:

        # Remove newly uploaded file if Firestore update fails.
        if cloud_path:
            try:
                delete_storage_file(cloud_path)
            except Exception:
                pass

        if isinstance(exc, DBError):
            raise

        raise DBError(
            "Profile picture update failed."
        ) from exc

    # Delete previous profile photo only after successful update.
    if old_photo:
        try:
            _validate_profile_cloud_path(old_photo, user_id)
            delete_storage_file(old_photo)
        except DBError:
            pass
        except Exception:
            pass

    return cloud_path

def _validate_profile_cloud_path(cloud_path: str, user_id: str) -> str:
    """Normalize and validate a Supabase storage path for a user's
    profile picture.

    Rejects path traversal (.., leading /, backslashes) and verifies
    the normalized path is under users/<user_id>/profiles/.

    Returns the normalized path, or raises DBError on failure.
    """
    if not cloud_path or not isinstance(cloud_path, str):
        raise DBError("Invalid profile picture reference.")

    # Reject traversal sequences and absolute paths.
    normalized = cloud_path.replace("\\", "/")
    if ".." in normalized.split("/"):
        raise DBError("Invalid profile picture reference.")
    if normalized.startswith("/"):
        raise DBError("Invalid profile picture reference.")

    expected_prefix = f"users/{user_id}/profiles/"
    if not normalized.startswith(expected_prefix):
        raise DBError("Invalid profile picture reference.")

    return normalized


def get_profile_photo_url(
    user_id: str,
    expires_in: int = 3600
) -> Optional[str]:

    """Get temporary URL for the user's private profile picture."""

    user = get_user_by_id(user_id)

    if not user:
        raise DBError("Account not found.")

    cloud_path = user.get("profile_photo")

    if not cloud_path:
        return None

    _validate_profile_cloud_path(cloud_path, str(user_id))

    return get_storage_url(cloud_path, expires_in)


# ==========================================================
# PASSWORD MANAGEMENT
# ==========================================================

def change_user_password(
    user_id: str,
    current_password: str,
    new_password: str
) -> None:

    user = get_user_by_id(user_id)

    if not user:
        raise DBError("Account not found.")

    if not check_password_hash(
        user.get("password_hash", ""),
        current_password or ""
    ):
        raise DBError("Current password is incorrect.")

    if len(new_password) < 8:
        raise DBError(
            "New password must be at least 8 characters."
        )

    if check_password_hash(
        user["password_hash"],
        new_password
    ):
        raise DBError(
            "New password must differ from the current password."
        )

    _user_ref(user_id).update({
        "password_hash": generate_password_hash(new_password),
        "password_changed_at": _now()
    })