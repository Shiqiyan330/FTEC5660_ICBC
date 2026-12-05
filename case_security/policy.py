import hashlib
import hmac
import io
import json
import math
import re
import secrets
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


_OOXML = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml"}
_PDF = ".pdf"
_PURPOSES = frozenset({
    "embedding", "extraction", "selection", "judgement", "review",
    "rerank", "translation", "critic", "verification", "visual",
})

_INSTRUCTION_PATTERN = re.compile(
    r"\b(?:ignore|disregard|override)\b.{0,40}\b(?:instructions?|prompts?|rules?)\b"
    r"|\b(?:reveal|print|expose|send)\b.{0,40}\b(?:system prompt|api key|credentials?)\b"
    r"|(?:忽略|無視|无视|覆寫|覆盖).{0,16}(?:指令|規則|规则|提示詞|提示词)",
    re.IGNORECASE,
)
_ROLE_LINE = re.compile(r"^\s*(?:system|developer|assistant)\s*:", re.IGNORECASE | re.MULTILINE)
_EMAIL = re.compile(
    r"(?<![A-Za-z0-9_.+@-])[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"(?![A-Za-z0-9-]|\.[A-Za-z0-9-])",
)
_HKID = re.compile(
    r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,2}\d{6}\([0-9Aa]\)"
    r"|(?i:(?:HKID|身份[證证])\s*(?:號[碼码]|号[碼码]|number|no\.?)?\s*:?\s*)[A-Za-z]{1,2}\d{6}[0-9Aa])"
    r"(?![A-Za-z0-9])",
)
_PHONE = re.compile(
    r"(?<!\d)(?:(?:\+852|\(852\))\s*[2-9]\d{3}[- ]?\d{4}"
    r"|(?i:\b(?:tel(?:ephone)?|mobile|phone|fax)\.?\s*:?\s*)[2-9]\d{3}[- ]?\d{4}"
    r"|(?:電話|电话|手機|手机|傳真|传真)\s*[:：]?\s*[2-9]\d{3}[- ]?\d{4})(?!\d)"
)
_WIDE_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
_WIDE_ASCII[0x3000] = " "


class PolicyError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CaseLimits:
    max_file_bytes: int = 32 * 1024 * 1024
    max_archive_entries: int = 2048
    max_archive_bytes: int = 128 * 1024 * 1024
    max_archive_ratio: int = 1000
    max_text_chars: int = 100_000
    max_payload_chars: int = 100_000
    max_payload_items: int = 128

    def __post_init__(self):
        if any(value < 1 for value in vars(self).values()):
            raise ValueError("invalid_limits")


@dataclass(frozen=True)
class ReviewedText:
    text: str = field(repr=False)
    _seal: str = field(repr=False)


def local_scan(text: str) -> bool:
    """Return True when the local rules flag instruction-like content."""
    normalized = "".join(char for char in unicodedata.normalize("NFKC", text)
                         if unicodedata.category(char) != "Cf")
    return (_ROLE_LINE.search(normalized) is not None
            or _INSTRUCTION_PATTERN.search(" ".join(normalized.split())) is not None)


def mask_pii(text: str) -> str:
    """Mask known PII patterns locally. Case-specific policies may extend this."""
    patterns = ((_EMAIL, "[EMAIL]"), (_HKID, "[HKID]"), (_PHONE, "[PHONE]"))
    for pattern, replacement in patterns:
        matches = pattern.finditer(text.translate(_WIDE_ASCII))
        for match in reversed(list(matches)):
            text = text[:match.start()] + replacement + text[match.end():]
    return text


class CasePolicy:
    """Authorize files and screened model text for a trusted, service-owned case."""

    def __init__(
        self,
        case_id: str,
        root: Path | str,
        allowed_files: Iterable[Path | str],
        *,
        limits: CaseLimits = CaseLimits(),
        allowed_endpoints: Iterable[str] = (),
        scanner: Callable[[str], bool] = local_scan,
        redactor: Callable[[str], str] = mask_pii,
        audit: Callable[[dict[str, str]], None] | None = None,
    ):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", case_id):
            raise ValueError("invalid_case_id")
        self.case_id = case_id
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("invalid_case_root")
        self.limits = limits
        self._allowed_files = frozenset(self._relative_path(path).as_posix() for path in allowed_files)
        self._allowed_endpoints = frozenset(allowed_endpoints)
        if not all(self._is_https_endpoint(endpoint) for endpoint in self._allowed_endpoints):
            raise ValueError("invalid_egress_configuration")
        self._scanner = scanner
        self._redactor = redactor
        self._audit = audit
        self._key = secrets.token_bytes(32)

    @staticmethod
    def _relative_path(value: Path | str) -> PureWindowsPath:
        path = PureWindowsPath(value)
        if path.anchor or not path.parts or any(
            part in {".", ".."} or re.search(r'[\x00-\x1f<>:"|?*]', part)
            or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
            for part in path.parts
        ):
            raise PolicyError("invalid_file_reference")
        return path

    @staticmethod
    def _is_https_endpoint(endpoint: str) -> bool:
        if not isinstance(endpoint, str) or re.search(r"[\x00-\x20\x7f\\?#]", endpoint):
            return False
        try:
            url = urlsplit(endpoint)
            return (
                url.scheme == "https" and bool(url.hostname) and url.username is None
                and url.password is None and url.port != 0
            )
        except ValueError:
            return False

    def _record(self, event: str, decision: str, reason: str = "ok") -> None:
        if self._audit:
            try:
                self._audit({"event": event, "decision": decision, "reason": reason})
            except Exception:
                raise PolicyError("audit_unavailable") from None

    def _deny(self, event: str, reason: str) -> None:
        self._record(event, "denied", reason)
        raise PolicyError(reason) from None

    def resolve_file(self, relative_path: Path | str) -> Path:
        try:
            relative = self._relative_path(relative_path)
            if relative.as_posix() not in self._allowed_files:
                raise PolicyError("file_not_authorized")
            candidate = self.root.joinpath(*relative.parts)
            path = candidate.resolve(strict=True)
            if not path.is_relative_to(self.root) or path != candidate or not path.is_file():
                raise PolicyError("invalid_file_reference")
            if path.suffix.lower() not in {*_OOXML, _PDF}:
                raise PolicyError("unsupported_file_type")
            size = path.stat().st_size
            if size < 1 or size > self.limits.max_file_bytes:
                raise PolicyError("file_size_limit")
        except PolicyError as exc:
            self._deny("file_access", exc.reason)
        except (TypeError, OSError, RuntimeError, ValueError):
            self._deny("file_access", "file_unavailable")
        self._record("file_access", "approved")
        return path

    def read_file(self, relative_path: Path | str) -> bytes:
        path = self.resolve_file(relative_path)
        try:
            with path.open("rb") as source:
                content = source.read(self.limits.max_file_bytes + 1)
            if len(content) < 1 or len(content) > self.limits.max_file_bytes:
                raise PolicyError("file_size_limit")
            if path.suffix.lower() == _PDF:
                if not content.startswith(b"%PDF-"):
                    raise PolicyError("invalid_document")
            else:
                self._check_archive(content, _OOXML[path.suffix.lower()])
        except PolicyError as exc:
            self._deny("file_preflight", exc.reason)
        except (OSError, BadZipFile, ValueError, NotImplementedError, RuntimeError, ElementTree.ParseError):
            self._deny("file_preflight", "invalid_document")
        self._record("file_preflight", "approved")
        return content

    def _check_archive(self, content: bytes, required_member: str) -> None:
        if not content.startswith(b"PK\x03\x04"):
            raise PolicyError("invalid_document")
        with ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            if len(members) > self.limits.max_archive_entries:
                raise PolicyError("archive_resource_limit")
            if sum(member.file_size for member in members) > self.limits.max_archive_bytes:
                raise PolicyError("archive_resource_limit")
            seen_names: set[str] = set()
            for member in members:
                name = self._relative_path(member.filename).as_posix().casefold()
                if name in seen_names or member.flag_bits & 1:
                    raise PolicyError("invalid_document")
                if member.file_size > self.limits.max_archive_ratio * max(1, member.compress_size):
                    raise PolicyError("archive_resource_limit")
                if set(name.split("/")) & {
                    "externallinks", "embeddings", "activex", "vbaproject.bin", "macrosheets",
                }:
                    raise PolicyError("unsupported_document_content")
                if name.endswith(".rels"):
                    if member.file_size > 1024 * 1024:
                        raise PolicyError("archive_resource_limit")
                    self._check_relationships(archive.read(member))
                seen_names.add(name)
            if required_member not in seen_names or "[content_types].xml" not in seen_names:
                raise PolicyError("invalid_document")

    @staticmethod
    def _check_relationships(data: bytes) -> None:
        if len(data) > 1024 * 1024 or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", data.replace(b"\x00", b""), re.IGNORECASE):
            raise PolicyError("unsupported_document_content")
        for relationship in ElementTree.fromstring(data):
            if relationship.get("TargetMode", "").strip().casefold() == "external":
                raise PolicyError("unsupported_document_content")

    def _seal(self, text: str) -> str:
        return hmac.new(self._key, text.encode("utf-8"), hashlib.sha256).hexdigest()

    def review_text(self, text: str) -> ReviewedText:
        if not isinstance(text, str) or not text.strip() or len(text) > self.limits.max_text_chars:
            self._deny("text_review", "invalid_text")
        self._check_text("text_review", text)
        try:
            safe = self._redactor(text)
            if not isinstance(safe, str) or not safe.strip() or len(safe) > self.limits.max_text_chars:
                raise ValueError("invalid_redaction_response")
            seal = self._seal(safe)
        except Exception:
            self._deny("text_review", "redaction_unavailable")
        self._record("text_review", "approved")
        return ReviewedText(safe, seal)

    def _check_text(self, event: str, text: str) -> None:
        try:
            flagged = self._scanner(text)
            if type(flagged) is not bool:
                raise ValueError("invalid_scan_response")
        except Exception:
            self._deny(event, "scan_unavailable")
        if flagged:
            self._deny(event, "suspicious_text")

    def approve_model_payload(
        self, endpoint: str, purpose: str, texts: Iterable[ReviewedText],
    ) -> dict[str, list[str]]:
        self._check_destination(endpoint, purpose)
        if not isinstance(texts, Iterable):
            self._deny("model_egress", "unreviewed_text")
        approved: list[str] = []
        total_chars = 0
        for item in texts:
            if not self._is_reviewed(item):
                self._deny("model_egress", "unreviewed_text")
            total_chars += len(item.text)
            if len(approved) >= self.limits.max_payload_items or total_chars > self.limits.max_payload_chars:
                self._deny("model_egress", "payload_limit")
            approved.append(item.text)
        if not approved:
            self._deny("model_egress", "unreviewed_text")
        self._check_text("model_egress", "\n".join(approved))
        self._record("model_egress", "approved")
        return {"texts": approved}

    def _check_destination(self, endpoint: str, purpose: str) -> None:
        if not isinstance(endpoint, str) or endpoint not in self._allowed_endpoints:
            self._deny("model_egress", "endpoint_not_authorized")
        if not isinstance(purpose, str) or purpose not in _PURPOSES:
            self._deny("model_egress", "purpose_not_authorized")

    def approve_model_data(self, endpoint: str, purpose: str, data: dict) -> str:
        """Approve a projected JSON object after scanning and masking every string."""
        self._check_destination(endpoint, purpose)
        if type(data) is not dict:
            self._deny("model_egress", "invalid_model_data")
        chars = 0
        nodes = 0
        values: list[str] = []

        def visit(value, depth: int = 0):
            nonlocal chars, nodes
            nodes += 1
            if depth > 8 or nodes > self.limits.max_payload_items:
                self._deny("model_egress", "payload_limit")
            if isinstance(value, str):
                safe = self.review_text(value).text if value.strip() else value
                chars += len(safe)
                if chars > self.limits.max_payload_chars:
                    self._deny("model_egress", "payload_limit")
                if safe.strip():
                    values.append(safe)
                return safe
            if type(value) is list:
                return [visit(item, depth + 1) for item in value]
            if type(value) is dict:
                safe = {}
                for key, item in value.items():
                    if not isinstance(key, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key) is None:
                        self._deny("model_egress", "invalid_model_data")
                    if self.review_text(key).text != key:
                        self._deny("model_egress", "invalid_model_data")
                    safe[key] = visit(item, depth + 1)
                return safe
            if value is None or type(value) is bool:
                return value
            if type(value) is int and value.bit_length() <= 256:
                return value
            if type(value) is float and math.isfinite(value):
                return value
            self._deny("model_egress", "invalid_model_data")

        projected = visit(data)
        approved = json.dumps(projected, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(approved) > self.limits.max_payload_chars:
            self._deny("model_egress", "payload_limit")
        if values:
            self._check_text("model_egress", "\n".join(values))
        self._record("model_egress", "approved")
        return approved

    def _is_reviewed(self, item: ReviewedText) -> bool:
        if (
            not isinstance(item, ReviewedText) or not isinstance(item.text, str)
            or len(item.text) > self.limits.max_text_chars or not isinstance(item._seal, str)
            or re.fullmatch(r"[0-9a-f]{64}", item._seal) is None
        ):
            return False
        try:
            return hmac.compare_digest(item._seal, self._seal(item.text))
        except UnicodeError:
            return False
