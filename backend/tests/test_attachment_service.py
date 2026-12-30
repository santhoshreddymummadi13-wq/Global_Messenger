import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

from backend.app.services import attachment_service
from backend.app.services.attachment_service import (
    FileTooLargeError,
    UnsupportedFileTypeError,
    get_attachment_for_member,
    validate_file_payload,
)
from backend.app.services.message_service import (
    ConversationMembershipRequiredError,
)


class AttachmentValidationTests(unittest.TestCase):
    def test_accepts_utf8_text_and_sanitizes_path(self) -> None:
        result = validate_file_payload(
            "..\\private\\notes.txt",
            "text/plain",
            b"Hello",
        )

        self.assertEqual(result, ("notes.txt", "text/plain", ".txt"))

    def test_rejects_mime_mismatch(self) -> None:
        with self.assertRaises(UnsupportedFileTypeError):
            validate_file_payload("notes.txt", "image/png", b"Hello")

    def test_rejects_invalid_image_signature(self) -> None:
        with self.assertRaises(UnsupportedFileTypeError):
            validate_file_payload("image.png", "image/png", b"not a PNG")

    def test_rejects_files_over_the_size_limit(self) -> None:
        content = b"x" * (attachment_service.MAX_FILE_SIZE_BYTES + 1)

        with self.assertRaises(FileTooLargeError):
            validate_file_payload("large.txt", "text/plain", content)

    def test_accepts_a_docx_container_without_extracting_it(self) -> None:
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", "<document/>")

        result = validate_file_payload(
            "document.docx",
            "application/octet-stream",
            buffer.getvalue(),
        )

        self.assertEqual(
            result[:2],
            (
                "document.docx",
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            ),
        )


class AttachmentDownloadAuthorizationTests(unittest.TestCase):
    def test_non_member_cannot_download_attachment(self) -> None:
        db = Mock()
        db.scalar.side_effect = [1, None]

        with self.assertRaises(ConversationMembershipRequiredError):
            get_attachment_for_member(db, 1, 4, 8)

        self.assertEqual(db.scalar.call_count, 2)

    def test_member_gets_only_a_file_inside_the_storage_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "stored.png"
            file_path.write_bytes(b"png")
            attachment = SimpleNamespace(storage_key="stored.png")
            db = Mock()
            db.scalar.side_effect = [1, 8, attachment]

            with patch.object(attachment_service, "FILE_DIRECTORY", Path(directory)):
                found_attachment, found_path = get_attachment_for_member(
                    db,
                    1,
                    4,
                    8,
                )
                self.assertIs(found_attachment, attachment)
                self.assertEqual(found_path.name, "stored.png")
                self.assertTrue(found_path.is_file())


if __name__ == "__main__":
    unittest.main()
